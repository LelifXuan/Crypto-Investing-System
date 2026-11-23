"""Browser plugin not available: scoped controls -> data/identity, LKG and SPA proof."""

import os
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, _btc_payload


def scoped_payload(expiry="2026-12-25", bucket="60D"):
    value = _btc_payload()
    value["selection"] = {
        "expiry_mode": "fixed",
        "selected_expiry": expiry,
        "maturity_bucket": bucket,
        "window": "365D",
        "strike_range_pct": "all",
    }
    value["data_timestamp"] = "2026-10-26T12:00:00Z"
    value["generated_at"] = "2026-10-26T12:00:00Z"
    value["hedge_context"] = {"spot_price": 100000}
    value["options"]["standard_expiries"] = ["2026-12-25", "2027-03-26"]
    labels = [(date(2026, 10, 26) - timedelta(days=179 - i)).isoformat() for i in range(180)]
    offset = 10 if expiry == "2027-03-26" else 0

    def chart(title, series, labels=labels):
        return {
            "title": title,
            "type": "line",
            "status": "ok",
            "labels": labels,
            "metadata": {
                "data_points": len(labels),
                "actual_window": "365D",
                "providers": ["fixture"],
            },
            "datasets": [
                {"label": name, "data": data, "value_format": "number"} for name, data in series
            ],
        }

    value["futures"]["charts"]["leverage_pressure_timeline"] = chart(
        "杠杆压力时间线",
        [
            ("BTC 价格", [100000 + i for i in range(180)]),
            ("聚合 OI", [1_000_000_000 + i * 1000 for i in range(180)]),
            ("Funding Z", [0.1] * 180),
        ],
    )
    value["options"]["charts"] = {
        "key_levels_history": chart("关键价位迁移", [("Put Wall", [90000 + offset] * 180)]),
        "strike_surface": chart(
            "行权价分布",
            [("Call OI", [1 + offset, 2, 3, 4, 5, 6, 7])],
            [50000, 75000, 90000, 100000, 110000, 125000, 150000],
        ),
        "options_risk_premium_history": chart(
            "期权风险",
            [
                ("25D Skew", [0.01 + offset / 100 + int(bucket[:-1]) / 1000] * 180),
                ("Call 保护成本", [0.02 + int(bucket[:-1]) / 1000] * 180),
            ],
        ),
    }
    value["chart_layout"]["sections"] = [
        {"id": "summary", "title": "总览", "charts": ["leverage_pressure_timeline"]},
        {"id": "futures", "title": "期货 / 永续", "charts": []},
        {"id": "options", "title": "期权结构", "charts": list(value["options"]["charts"])},
    ]
    return value


def install_scoped(page, state):
    def respond(route):
        url = route.request.url
        if "/btc-derivatives/dashboard" not in url:
            fixture_api(route)
            return
        assert "/refresh" not in url, "Changing display scope must not fetch sources"
        params = parse_qs(urlparse(url).query)
        state.setdefault("reads", []).append(params)
        assert params.get("window") == ["365D"]
        assert params.get("strike_range_pct") == ["all"]
        if state.get("hold"):
            state.setdefault("held", []).append(route)
            return
        if state.get("empty"):
            route.fulfill(json={"snapshot_state": "data_insufficient"})
            return
        route.fulfill(
            json=scoped_payload(
                params.get("expiry", ["2026-12-25"])[0], params.get("maturity_bucket", ["60D"])[0]
            )
        )

    page.route("**/api/v1/**", respond)


def choose(page, control, value):
    page.locator(f'[data-dropdown-id="{control}"]').click()
    page.get_by_role("option", name=value, exact=True).click()


def ready(page):
    page.wait_for_function("""() => document.querySelectorAll('.btc-chart-card canvas').length === 5
      && [...document.querySelectorAll('.btc-chart-card canvas')].every(c => Chart.getChart(c))""")


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_local_controls_keep_unrelated_charts_scroll_and_focus(width, height, tmp_path):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state, errors = {}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        install_scoped(page, state)
        response = page.goto(f"{BASE_URL}/btc-derivatives-page", wait_until="domcontentloaded")
        assert response.status == 200 and "衍生品" in page.title()
        ready(page)
        expect(page.locator("#btc-chart-controls, .btc-locked-control")).to_have_count(0)
        options = page.locator('[data-chart-section="options"]')
        expect(options.locator('[data-dropdown-id="btc-selected-expiry"]')).to_have_count(1)
        expect(
            options.locator(".btc-risk-group [data-dropdown-id='btc-maturity-bucket']")
        ).to_have_count(1)
        expect(
            options.locator(
                "[data-chart-id='strike_surface'] [data-dropdown-id='btc-strike-range']"
            )
        ).to_have_count(1)
        reads = len(state["reads"])
        # Exercise a real window change even though the default is now 30D.
        choose(page, "btc-window", "中期 90D")
        ready(page)
        page.evaluate("""() => {window.savedCharts = Object.fromEntries(
          [...document.querySelectorAll('.btc-chart-card canvas')]
            .map(c => [c.id,Chart.getChart(c)]));}""")
        control = page.locator('[data-dropdown-id="btc-window"]')
        control.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
        before = control.bounding_box()["y"]
        choose(page, "btc-window", "短期 30D")
        ready(page)
        assert abs(control.bounding_box()["y"] - before) <= 1
        expect(control).to_be_focused()
        assert (
            page.locator("#btc-chart-leverage_pressure_timeline").evaluate(
                "el => Chart.getChart(el).data.labels.length"
            )
            == 30
        )
        assert page.evaluate("""() => Object.entries(savedCharts).filter(([id]) =>
          !id.includes('leverage_pressure')).every(([id,chart]) =>
            Chart.getChart(document.getElementById(id))===chart)""")
        choose(page, "btc-strike-range", "±10%")
        ready(page)
        assert page.locator("#btc-chart-strike_surface").evaluate(
            "el => Chart.getChart(el).data.labels"
        ) == [90000, 100000, 110000]
        choose(page, "btc-window-options_risk_premium_history-sentiment", "短期 30D")
        ready(page)
        assert page.evaluate(
            "() => {const id='btc-chart-options_risk_premium_history-hedge_cost';"
            "return Chart.getChart(document.getElementById(id)) === savedCharts[id];}"
        )
        assert len(state["reads"]) == reads
        with page.expect_response(lambda r: "/btc-derivatives/dashboard" in r.url):
            choose(page, "btc-maturity-bucket", "90D")
        ready(page)
        assert (
            page.evaluate(
                "Chart.getChart(document.getElementById('btc-chart-leverage_pressure_timeline')).data.labels.length"
            )
            == 30
        )
        assert "90D" in options.locator('[data-dropdown-id="btc-maturity-bucket"]').inner_text()
        with page.expect_response(lambda r: "/btc-derivatives/dashboard" in r.url):
            choose(page, "btc-selected-expiry", "2027-03-26")
        expect(options.locator(".btc-options-context")).to_contain_text("2027-03-26")
        ready(page)
        assert page.locator("#btc-chart-strike_surface").evaluate(
            "el=>Chart.getChart(el).data.labels"
        ) == [90000, 100000, 110000]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        output = Path(os.getenv("VERIFY_SCREENSHOT_DIR", str(tmp_path))) / "btc-scoped-controls"
        output.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        page.screenshot(path=str(output / f"{width}x{height}.png"), full_page=True)
        assert not errors
        browser.close()


def test_filter_failure_and_late_response_keep_committed_snapshot_and_cancel_on_exit():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors = {}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_scoped(page, state)
        page.goto(f"{BASE_URL}/btc-derivatives-page", wait_until="domcontentloaded")
        ready(page)
        original = page.locator("#btc-chart-strike_surface").evaluate(
            "el=>Chart.getChart(el).data.datasets[0].data"
        )
        state["empty"] = True
        choose(page, "btc-selected-expiry", "2027-03-26")
        expect(page.locator("#btc-options-status")).to_contain_text("已保留原到期日")
        expect(page.locator('[data-dropdown-id="btc-selected-expiry"]')).to_contain_text(
            "2026-12-25"
        )
        assert (
            page.locator("#btc-chart-strike_surface").evaluate(
                "el=>Chart.getChart(el).data.datasets[0].data"
            )
            == original
        )
        state.update(empty=False, hold=True)
        with page.expect_request(lambda r: "/btc-derivatives/dashboard" in r.url):
            choose(page, "btc-selected-expiry", "2027-03-26")
        expect(page.locator("#btc-options-status")).to_contain_text("正在读取 2027-03-26")
        expect(page.locator(".btc-options-context")).to_contain_text("2026-12-25")
        page.locator('a[href="/indicators-page"]').first.evaluate("el=>el.click()")
        expect(page.locator(".analysis-hero-card")).to_be_visible()
        held = state["held"].pop()
        held.fulfill(json=deepcopy(scoped_payload("2027-03-26")))
        expect(page.locator(".btc-derivatives-page")).to_have_count(0)
        state["hold"] = False
        page.locator('a[href="/btc-derivatives-page"]').first.evaluate("el=>el.click()")
        ready(page)
        expect(page.locator(".btc-options-context")).to_contain_text("2026-12-25")
        assert not errors
        browser.close()


def test_quick_expiry_then_tenor_cancels_older_projection():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors, aborted = {}, [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("requestfailed", lambda request: aborted.append(request.url))
        install_scoped(page, state)
        page.goto(f"{BASE_URL}/btc-derivatives-page", wait_until="domcontentloaded")
        ready(page)
        page.evaluate(
            "window.originalOverview = Chart.getChart(document.getElementById("
            "'btc-chart-leverage_pressure_timeline'))"
        )
        state["hold"] = True
        with page.expect_request(lambda r: "/btc-derivatives/dashboard" in r.url):
            choose(page, "btc-selected-expiry", "2027-03-26")
        expect(page.locator("#btc-options-status")).to_contain_text("正在读取 2027-03-26")
        state["hold"] = False
        with page.expect_response(lambda r: "/btc-derivatives/dashboard" in r.url):
            choose(page, "btc-maturity-bucket", "90D")
        expect(page.locator(".btc-options-context")).to_contain_text("2027-03-26")
        ready(page)
        state["held"].pop().fulfill(json=scoped_payload("2027-03-26", "60D"))
        expect(page.locator('[data-dropdown-id="btc-maturity-bucket"]')).to_contain_text("90D")
        assert page.evaluate("""() => {
            const chart=Chart.getChart(document.getElementById(
                'btc-chart-options_risk_premium_history-hedge_cost'));
            return Math.abs(chart.data.datasets[0].data.at(-1)-0.11)<1e-10;
        }""")
        assert page.evaluate(
            "Chart.getChart(document.getElementById("
            "'btc-chart-leverage_pressure_timeline')) === originalOverview"
        )
        assert any("expiry=2027-03-26" in url for url in aborted)
        assert not errors
        browser.close()
