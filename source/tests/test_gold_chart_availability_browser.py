"""Gold chart states distinguish absent, unreadable, invalid and recovered data."""

import copy

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import expect, sync_playwright
from test_gold_direction_card import LONG_PAYLOAD, _route_gold


def test_gold_chart_missing_failure_and_recovery(base_url, tmp_path):
    payload = copy.deepcopy(LONG_PAYLOAD)
    token = payload["chart_series_or_chart_token"]
    token["count"] = 0
    state = {"chart": "unavailable", "requests": 0}
    rows = [
        {
            "ts_open": f"2026-06-{i + 1:02d}T00:00:00+00:00",
            "open": str(100 + i),
            "high": str(101 + i),
            "low": str(99 + i),
            "close": str(100 + i),
            "volume": "42",
        }
        for i in range(28)
    ]

    def chart_response(route):
        state["requests"] += 1
        if state["chart"] == "unavailable":
            return route.fulfill(status=503, json={"detail": "synthetic unavailable"})
        if state["chart"] == "invalid":
            return route.fulfill(json={"candles": [{**rows[0], "close": None}]})
        return route.fulfill(json={"candles": rows})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors, requests = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: requests.append(request.url))
            page.route("**/api/v1/**", lambda route: route.fulfill(json={}))
            _route_gold(page, payload)
            page.route("**/api/v1/gold/workbench/charts/**", chart_response)
            response = page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            assert response.status == 200
            expect(page.locator(".gold-chart-grid-empty")).to_contain_text("暂无黄金日线")
            expect(page.locator(".gold-chart-grid-empty")).not_to_contain_text("正在读取")

            token["count"] = len(rows)
            page.reload(wait_until="domcontentloaded")
            expect(page.locator(".gold-chart-grid-empty")).to_contain_text("图表数据暂不可读")
            assert page.locator(".gold-chart-grid canvas").count() == 0
            page.locator("details").evaluate_all("items => items.forEach(item => item.open = true)")
            page.screenshot(path=str(tmp_path / "gold-chart-unavailable.png"), full_page=True)

            state["chart"] = "invalid"
            page.reload(wait_until="domcontentloaded")
            expect(page.locator(".gold-chart-grid-empty")).to_contain_text("图表数据异常")
            assert page.locator(".gold-chart-grid canvas").count() == 0

            state["chart"] = "ready"
            previous_requests = state["requests"]
            page.evaluate("window.dispatchEvent(new Event('online'))")
            try:
                page.wait_for_function(
                    """() => window.Chart && window.Chart.getChart(
                      document.getElementById('gold-canvas-price'))""",
                    timeout=30000,
                )
            except PlaywrightTimeout as exc:
                details = page.evaluate(
                    """() => ({hidden: document.hidden, active: document.activeElement?.tagName,
                      policyOpen: document.querySelector('[data-gold-disclosure="policy"]')?.open,
                      chart: document.querySelector('.gold-chart-grid-empty')
                        ?.dataset.goldChartState})"""
                )
                raise AssertionError((state, details, requests)) from exc
            assert state["requests"] > previous_requests
            assert page.locator(".gold-chart-grid-empty").count() == 0
            assert not errors
        finally:
            browser.close()
