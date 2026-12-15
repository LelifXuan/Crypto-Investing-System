"""Chart-first analysis pages: first-screen geometry and data-backed mini visuals."""

import pytest
from playwright.sync_api import expect, sync_playwright
from reference_fixtures import install_spot_fixtures
from test_analysis_workbench import analysis_payload, capture_errors, install_fixture
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL


def _wait_settled(page):
    expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
    expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)
    expect(page.locator("#analysis-signal-cards.is-stagger-revealing")).to_have_count(0)
    page.wait_for_function("""() =>
        window.Chart?.getChart(document.querySelector('#analysis-price-chart'))
          ?.data?.labels?.length > 0""")


@pytest.mark.parametrize(
    "path",
    [
        "/indicators-page",
        "/stocks/indicators",
        "/traditional/indicators",
    ],
)
def test_price_chart_and_cards_fit_the_first_screen(path):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        install_fixture(page, {})
        install_spot_fixtures(page)
        response = page.goto(BASE_URL + path, wait_until="domcontentloaded")
        assert response.status == 200
        _wait_settled(page)
        geometry = page.evaluate("""() => {
          const cards = [...document.querySelectorAll('#analysis-signal-cards > .signal-card')];
          const box = selector => {
            const el = document.querySelector(selector);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return {top: Math.round(r.top + scrollY),
              bottom: Math.round(r.bottom + scrollY), height: Math.round(r.height)};
          };
          return {
            copySize: parseFloat(getComputedStyle(cards[0].querySelector('.signal-copy')).fontSize),
            cards: cards.map(c => {
              const r = c.getBoundingClientRect();
              const copy = c.querySelector('.signal-copy').getBoundingClientRect();
              return {top: Math.round(r.top + scrollY), height: Math.round(r.height),
                copyTop: Math.round(copy.top - r.top), copyHeight: Math.round(copy.height),
                scrollOverflow: c.scrollHeight > c.clientHeight + 1};
            }),
            canvas: box('#analysis-price-chart'),
            wrap: box('.analysis-chart-ema .chart-wrap'),
          };
        }""")
        assert len(geometry["cards"]) == 9
        assert geometry["copySize"] >= 15
        assert len({card["top"] for card in geometry["cards"]}) == 2
        assert (
            max(card["height"] for card in geometry["cards"])
            - min(card["height"] for card in geometry["cards"])
            <= 1
        )
        assert (
            max(card["copyTop"] for card in geometry["cards"])
            - min(card["copyTop"] for card in geometry["cards"])
            <= 1
        )
        assert not any(card["scrollOverflow"] for card in geometry["cards"])
        assert geometry["canvas"]["top"] <= 900
        assert geometry["canvas"]["bottom"] <= 1440
        assert geometry["wrap"]["bottom"] <= 1440
        assert page.locator(".analysis-chart-grid canvas").count() == 6
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        browser.close()


def test_risk_and_chart_caption_follow_the_selected_instrument():
    """Exercise pending, mismatched, superseded and successful spot publications."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        install_fixture(page, {})
        install_spot_fixtures(page)
        pending = []

        def bundle(instrument, falling=False):
            payload = analysis_payload(32 if falling else 62)
            payload["instrument_id"] = instrument
            for i, candle in enumerate(payload["candles"]):
                candle["instrument_id"] = instrument
                if falling:
                    price = 500 - i
                    candle.update(
                        open=str(price + 1),
                        high=str(price + 2),
                        low=str(price - 2),
                        close=str(price),
                    )
            if falling:
                payload["candles"][-1].update(close="135", low="130")
            else:
                payload["candles"][-1].update(close="450", high="460")
            return payload

        def route_bundle(route):
            if "instrument_id=xmu-usdt" in route.request.url:
                route.fulfill(json=bundle("xmu-usdt"))
            else:
                pending.append(route)

        page.route("**/api/v1/analysis/bundle?*", route_bundle)
        page.goto(BASE_URL + "/stocks/indicators?instrument=xmu-usdt&timeframe=1d")
        _wait_settled(page)
        summary = page.locator("#analysis-summary")
        caption = page.locator("#analysis-window-copy")
        expect(summary).to_contain_text("追高风险")

        def switch(symbol):
            with page.expect_request("**/analysis/bundle?instrument_id=x" + symbol + "-usdt&*"):
                page.locator(f'.instrument-pill[data-instrument-id="x{symbol}-usdt"]').click()
            expect(summary).not_to_contain_text("追高风险")
            expect(caption).to_have_text("")
            assert not caption.get_attribute("title")
            assert not caption.get_attribute("aria-label")

        switch("amd")
        # A mismatched response must leave the failed view clear.
        pending.pop().fulfill(json=bundle("xmu-usdt"))
        expect(page.locator("#page-root")).to_have_attribute(
            "data-analysis-availability", "unavailable"
        )
        assert not caption.get_attribute("title")
        expect(summary).to_have_text("")
        switch("wdc")
        switch("nvda")
        pending.pop().fulfill(json=bundle("xnvda-usdt", falling=True))
        _wait_settled(page)
        pending.pop().fulfill(json=bundle("xwdc-usdt"))
        expect(summary).to_contain_text("追空风险")
        expect(caption).to_contain_text("135")
        assert "追高" not in (caption.get_attribute("title") or "")
        assert not errors
        browser.close()


def test_single_point_obv_cci_do_not_fabricate_histories():
    payload = analysis_payload()
    count = len(payload["candles"])
    payload["secondary_indicator_series"].update(
        obv=[None] * (count - 1) + ["0"],
        cci_20=[None] * (count - 1) + ["0"],
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)

        def route_api(route):
            if "/analysis/bundle" in route.request.url:
                route.fulfill(json=payload)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        page.goto(BASE_URL + "/indicators-page", wait_until="domcontentloaded")
        _wait_settled(page)
        obv = page.locator('[data-workbench-id="analysis:obv"]')
        cci = page.locator('[data-workbench-id="analysis:cci"]')
        obv_viz = obv.locator(".signal-viz--obv")
        cci_viz = cci.locator(".signal-viz--cci")
        expect(obv_viz).to_have_attribute("data-viz-points", "1")
        expect(obv_viz).to_have_attribute("data-viz-latest", "0")
        expect(obv_viz.locator("svg path.viz-line")).to_have_count(0)
        expect(obv_viz.locator("svg circle")).to_have_count(1)
        expect(cci_viz).to_have_attribute("data-viz-points", "1")
        expect(cci_viz).to_have_attribute("data-viz-latest", "0")
        expect(cci_viz.locator("svg path.viz-line")).to_have_count(0)
        expect(cci_viz.locator("svg .viz-zero")).to_have_count(1)
        expect(cci_viz.locator("svg circle")).to_have_count(1)
        assert "1 个有效点" in (obv_viz.get_attribute("aria-label") or "")
        assert "1 个有效点" in (cci_viz.get_attribute("aria-label") or "")
        assert not errors
        browser.close()
