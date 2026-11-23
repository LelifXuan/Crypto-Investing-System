"""Presentation-only controls reuse the current page data without API work."""

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import capture_workbench


# P10 退役（ed1f798）：/monitoring-page 与 /macro-calendar-page 已 307 重定向到
# /context，对应 page 模块也不再是 SPA 入口。这两个参数测的是退役 URL，属于
# P10 遗留消费者（与 2026-11-21 的收盘/时钟返修无关）。留下范围在册不删，避免
# 把"测退役页"误当成本轮回归失败。
@pytest.mark.parametrize("page_id", ["structure", "btc"])
def test_view_controls_do_not_refetch_or_recompute(base_url, page_id):
    config = {
        "monitoring": (
            "/monitoring-page",
            "/monitoring/macro-overview",
            ".macro-home-card-body > details > summary",
        ),
        "structure": ("/structure-page", "/structure/tab/bundle", ".structure-chart-svg"),
        "btc": ("/btc-derivatives-page", "/btc-derivatives/dashboard", ".btc-audit-toggle"),
        "macro": ("/macro-calendar-page", "/macro/calendar", "#macro-calendar-toggle"),
    }
    route_path, endpoint, ready = config[page_id]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        requests, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def handle(route):
            url = route.request.url
            if endpoint in url:
                requests.append(route.request.method)
            if "/structure/tab/bundle" in url:
                route.fulfill(json=structure_payload())
            elif "/macro/calendar" in url:
                route.fulfill(json=[])
            else:
                fixture_api(route)

        page.route("**/api/v1/**", handle)
        page.goto(base_url + route_path, wait_until="domcontentloaded")
        expect(page.locator(ready).first).to_be_visible()
        before = len(requests)
        if page_id == "structure":
            for dropdown, label in [
                ("structure-system", "经典图形"),
                ("structure-confidence", "0.70+"),
                ("structure-viewmode", "完整快照"),
            ]:
                page.locator(f'[data-dropdown-id="{dropdown}"]').click()
                page.get_by_role("option", name=label, exact=True).click()
                expect(page.locator(".structure-chart-svg")).to_be_visible()
        elif page_id == "macro":
            page.locator("#macro-calendar-toggle").click()
            page.locator("#calendar-next-month").click()
            page.locator("#calendar-prev-month").click()
        elif page_id == "btc":
            # The retired manual protection planner must stay absent. Audit
            # disclosure is a current local view control with the same no-fetch
            # contract; verify its actual open/closed state, not just two clicks.
            expect(page.locator(".btc-protection-toggle")).to_have_count(0)
            toggle = page.locator(ready)
            expect(toggle).to_have_attribute("aria-expanded", "false")
            toggle.click()
            expect(toggle).to_have_attribute("aria-expanded", "true")
            expect(page.locator("#btc-audit-body")).to_be_visible()
            toggle.click()
            expect(toggle).to_have_attribute("aria-expanded", "false")
            expect(page.locator("#btc-audit-body")).to_be_hidden()
        else:
            page.locator(ready).first.click()
            page.locator(ready).first.click()
        page.wait_for_timeout(250)
        assert len(requests) == before, (page_id, requests)
        assert errors == []
        capture_workbench(page, f"cache-local-view-{page_id}")
        browser.close()
