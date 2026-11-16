"""Snapshot views expose comparisons, preserve details, and never duplicate OI history."""

from copy import deepcopy

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import finite_chart, install, payload_for
from test_workbench_browser_contract import capture_workbench


def visual_payload(venues=2):
    payload = payload_for()
    payload["data_timestamp"] = "2026-10-24T12:00:00Z"
    payload["chart_layout"]["sections"].append(
        {"id": "futures", "title": "期货 / 永续", "charts": ["term_structure"]}
    )

    def row(exchange, instrument, **kwargs):
        return (
            dict(
                exchange=exchange,
                instrument=instrument,
                timestamp=payload["data_timestamp"],
                normalization_version="futures-oi.v2",
            )
            | kwargs
        )

    payload["futures"]["rows"] = [
        row(
            "okx",
            "BTC-USDT-SWAP",
            open_interest_usd="6000000000",
            funding_rate=0.000000025,
            input_contract_version="okx-btc-swaps.v1",
            quote_currency="USDT",
            oi_currency="USD",
        ),
        row(
            "bybit",
            "BTCUSDT",
            open_interest_quote="4000000000",
            funding_rate=0,
            input_contract_version="bybit-btcusdt-perpetual.v1",
            quote_currency="USDT",
            oi_currency="USDT",
        ),
        row("binance_futures", "BTCUSDT", open_interest_usd=None),
        *[
            row("deribit", f"BTC-{index}", expiry=expiry, basis_pct=basis)
            for index, (expiry, basis) in enumerate(
                [
                    ("2026-11-13", -0.002),
                    ("2026-12-25", 0),
                    ("2027-03-26", 0.02),
                    ("2027-09-24", 0.045),
                    ("2026-09-25", 0.01),
                ]
            )
        ],
    ]
    if venues == 5:
        payload["futures"]["rows"].extend(
            [
                row("hyperliquid", "BTC-PERP", open_interest_usd="1000000000"),
                row("deribit", "BTC-PERPETUAL", open_interest_usd="1000000000"),
                row(
                    "bitget",
                    "BTCUSDT",
                    open_interest_quote="1000000000",
                    input_contract_version="bitget-btcusdt-perpetual.v1",
                    quote_currency="USDT",
                    oi_currency="USDT",
                ),
            ]
        )
    return payload


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800), (768, 1024)])
def test_futures_comparisons_are_readable_without_opening_contract_table(base_url, width, height):
    state = {"payload": visual_payload()}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install(page, state)
        response = page.goto(f"{base_url}/btc-derivatives-page", wait_until="domcontentloaded")
        assert response.status == 200
        finite_chart(page)
        section = page.locator('[data-chart-section="futures"]')
        expect(section.locator('[data-oi-currency="USD"]')).to_contain_text("$6B")
        expect(section.locator('[data-oi-currency="USDT"]')).to_contain_text("4B USDT")
        expect(section.locator("[data-oi-provider]")).to_have_count(2)
        expect(section.locator('[data-oi-provider="okx"]')).to_contain_text("100%")
        expect(section.locator("[data-basis-contract]")).to_have_count(4)
        expect(section.locator('[data-futures-view="basis"]')).to_contain_text("-0.2%")
        expect(section.locator('[data-futures-view="basis"]')).to_contain_text("4.5%")
        expect(page.locator("#btc-chart-aggregate_oi_90d")).to_have_count(0)
        details = section.locator("[data-futures-details]")
        assert not details.evaluate("e=>e.open")
        expect(details.locator("table")).to_have_count(2)
        for table in details.locator("table").all():
            expect(table).to_be_hidden()
        plot = section.locator(".btc-futures-basis-plot")
        page.wait_for_function("""() => {
          const host=document.querySelector('.btc-futures-basis-plot');
          return host?.querySelector('svg')?.viewBox.baseVal.width===Math.round(host.clientWidth);
        }""")
        if width == 2560:
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_function("""() => {
              const host=document.querySelector('.btc-futures-basis-plot');
              return host.querySelector('svg').viewBox.baseVal.width===Math.round(host.clientWidth);
            }""")
            page.set_viewport_size({"width": width, "height": height})
        assert plot.locator("svg").get_attribute("aria-label")
        capture_workbench(page, f"futures-comparisons-{width}x{height}")
        details.locator("summary").press("Enter")
        for table in details.locator("table").all():
            expect(table).to_be_visible()
        expect(details.locator("tbody tr")).to_have_count(8)
        expect(details.locator("tbody tr").first).to_contain_text("0.0000025%")
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["rows"][0]["open_interest_usd"] = "5000000000"
        wake_reader(page)
        expect(section.locator('[data-oi-provider="okx"]')).to_have_attribute(
            "data-oi-usd", "5000000000"
        )
        assert details.evaluate("e=>e.open")
        finite_chart(page)
        capture_workbench(page, f"futures-contract-details-{width}x{height}")
        state["next"] = deepcopy(state["payload"])
        state["next"]["futures"]["rows"] = []
        wake_reader(page)
        expect(section.locator(".btc-futures-visual-card")).to_have_count(0)
        expect(section.locator(".btc-futures-empty")).to_be_visible()
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()


@pytest.mark.parametrize("venues", [2, 5])
def test_futures_pair_stretches_both_cards_and_resizes_svg_without_feedback(base_url, venues):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install(page, {"payload": visual_payload(venues)})
        page.goto(f"{base_url}/btc-derivatives-page", wait_until="domcontentloaded")
        finite_chart(page)
        pair = page.locator(".btc-futures-evidence")
        pair.scroll_into_view_if_needed()
        for width, height in [(2560, 1440), (1280, 800), (2560, 1440)]:
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_function("""() => {
              const host=document.querySelector('.btc-futures-basis-plot');
              const box=host?.querySelector('svg')?.viewBox.baseVal;
              return box?.width===Math.round(host.clientWidth)
                && box?.height===Math.round(host.clientHeight);
            }""")
            geometry = pair.locator(".btc-futures-visual-card").evaluate_all(
                """els=>els.map(e=>{
                  const r=e.getBoundingClientRect();return [r.top,r.bottom,r.height];
                })"""
            )
            if width == 2560:
                assert abs(geometry[0][0] - geometry[1][0]) < 0.1
                assert abs(geometry[0][1] - geometry[1][1]) < 0.1
            samples = pair.evaluate("""async e => {
              const values=[];
              for(let i=0;i<20;i++) {
                await new Promise(requestAnimationFrame);
                values.push(e.getBoundingClientRect().height);
              }
              return values;
            }""")
            assert max(samples) - min(samples) < 0.1
        capture_workbench(page, f"futures-matched-heights-{venues}-venues")
        assert not errors
        browser.close()
