"""Browser plugin not available: history choices follow each rendered series."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_btc_scoped_controls_browser import choose, ready, scoped_payload
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL


def history_payload(days=16):
    value = scoped_payload()
    for chart in [
        value["futures"]["charts"]["leverage_pressure_timeline"],
        value["options"]["charts"]["key_levels_history"],
        value["options"]["charts"]["options_risk_premium_history"],
    ]:
        chart["labels"] = chart["labels"][-days:]
        for series in chart["datasets"]:
            series["data"] = series["data"][-days:]
    return value


@pytest.mark.parametrize("width,height", [(2560, 1440), (390, 844)])
def test_short_history_has_real_range_and_no_unavailable_choices(width, height, tmp_path):
    value, reads, errors = history_payload(), [], []

    def respond(route):
        if "/btc-derivatives/dashboard" in route.request.url:
            reads.append(route.request.url)
            route.fulfill(json=value)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        page.route("**/api/v1/**", respond)
        response = page.goto(f"{BASE_URL}/btc-derivatives-page")
        assert response.status == 200
        ready(page)
        expect(page.locator("[data-btc-chart-window]")).to_have_count(0)
        wall = page.locator('[data-chart-id="key_levels_history"]')
        expect(wall.locator(".btc-chart-head small")).to_contain_text(
            "2026-10-11 至 2026-10-26 UTC"
        )
        expect(wall.locator(".btc-chart-head small")).to_contain_text("16 个数据点")
        expect(wall).not_to_contain_text("365D")
        assert wall.locator("canvas").evaluate("el=>Chart.getChart(el).data.labels.length") == 16
        assert len(reads) == 1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        output = Path(os.getenv("VERIFY_SCREENSHOT_DIR", str(tmp_path))) / "history-availability"
        output.mkdir(parents=True, exist_ok=True)
        wall.scroll_into_view_if_needed()
        page.screenshot(path=str(output / f"short-{width}x{height}.png"), full_page=True)
        assert not errors
        browser.close()


def test_history_choices_are_local_per_series_and_reconcile_after_update():
    value, reads, errors = scoped_payload(), [], []
    # Emotion has 180 days, protection cost only 16. Leading missing values
    # cannot unlock long history choices for the protection chart.
    risk = value["options"]["charts"]["options_risk_premium_history"]
    risk["datasets"][1]["data"][:164] = [None] * 164

    def respond(route):
        if "/btc-derivatives/dashboard" in route.request.url:
            reads.append(route.request.url)
            route.fulfill(json=value)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", respond)
        page.goto(f"{BASE_URL}/btc-derivatives-page")
        ready(page)
        expect(
            page.locator('[data-btc-chart-window="options_risk_premium_history-hedge_cost"]')
        ).to_have_count(0)
        key = "btc-window-key_levels_history"
        page.locator(f'[data-dropdown-id="{key}"]').click()
        assert page.get_by_role("option").all_text_contents() == [
            "短期 30D",
            "中期 90D",
            "全部记录",
        ]
        page.keyboard.press("Escape")
        page.evaluate(
            "window.keptStrike=Chart.getChart(document.getElementById('btc-chart-strike_surface'))"
        )
        choose(page, key, "短期 30D")
        ready(page)
        expect(page.locator(f'[data-dropdown-id="{key}"]')).to_be_focused()
        assert (
            page.locator("#btc-chart-key_levels_history").evaluate(
                "el=>Chart.getChart(el).data.labels.length"
            )
            == 30
        )
        assert page.evaluate(
            "Chart.getChart(document.getElementById('btc-chart-strike_surface'))===keptStrike"
        )
        for label, count in [("中期 90D", 90), ("全部记录", 180), ("短期 30D", 30)] * 3:
            choose(page, key, label)
            ready(page)
            assert (
                page.locator("#btc-chart-key_levels_history").evaluate(
                    "el=>Chart.getChart(el).data.labels.length"
                )
                == count
            )
        assert len(reads) == 1
        value = history_payload()
        # Changing an existing snapshot scope uses the new supplied coverage.
        choose(page, "btc-selected-expiry", "2027-03-26")
        ready(page)
        expect(page.locator("[data-btc-chart-window]")).to_have_count(0)
        assert (
            page.locator("#btc-chart-key_levels_history").evaluate(
                "el=>Chart.getChart(el).data.labels.length"
            )
            == 16
        )
        assert len(reads) == 2
        assert not errors
        browser.close()
