"""Retired manual planning has no UI or requests; derivative evidence still works."""

from pathlib import Path

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import finite_chart, install, payload_for
from test_workbench_browser_contract import capture_workbench, reveal_tools

PAGE = Path(__file__).resolve().parents[1] / "app/static/pages/btc_derivatives.js"


def test_manual_planner_render_state_inputs_and_request_are_removed():
    source = PAGE.read_text(encoding="utf-8")
    for token in (
        "网格与现货保护规划",
        "生成保护方案",
        "LIMITED RISK PROTECTION",
        "renderHedgePlanner",
        "renderHedgePlan",
        "mountBtcHedgeDropdowns",
        "planBtcDerivativeHedge",
        "isHedgePlannerCollapsed",
        "btc-layout-row--protection",
    ):
        assert token not in source


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_planner_stays_removed_after_refresh_and_spa(base_url, width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        errors, requests = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("request", lambda request: requests.append(request.url))
        state = {
            "payload": payload_for(price_oi_state="price_down_oi_up", skew_state="put_skew_high")
        }
        install(page, state)

        def check_removed():
            expect(
                page.locator(
                    ".btc-protection-group, .btc-protection-toggle, #btc-protection-body, "
                    ".btc-hedge-form, .btc-hedge-result, .btc-layout-row--protection"
                )
            ).to_have_count(0)
            expect(page.locator("#page-root")).not_to_contain_text("网格与现货保护规划")
            expect(page.locator("#page-root")).not_to_contain_text("生成保护方案")
            expect(page.locator(".btc-direction-overview")).to_be_visible()
            finite_chart(page)

        response = page.goto(f"{base_url}/btc-derivatives-page", wait_until="domcontentloaded")
        assert response.status == 200 and "衍生品" in page.title()
        expect(page.locator("#btc-direction-title")).to_have_text("偏空")
        check_removed()
        state["payload"] = payload_for(price_oi_state="price_up_oi_up", skew_state="call_skew_high")
        wake_reader(page)
        expect(page.locator("#btc-direction-title")).to_have_text("偏多")
        check_removed()
        reveal_tools(page)
        page.locator('[data-page-link="knowledge-base"]').first.click()
        expect(page.locator(".knowledge-sections")).to_be_visible()
        page.locator('[data-page-link="btc-derivatives"]').first.click()
        expect(page.locator("#btc-direction-title")).to_have_text("偏多")
        check_removed()
        page.locator(".btc-audit-toggle").click()
        expect(page.locator(".btc-evidence-grid")).to_be_visible()
        guide = page.locator(".page-guide-fab")
        if guide.is_visible() and guide.get_attribute("aria-expanded") != "true":
            guide.click()
        capture_workbench(page, f"derivatives-planner-removed-{width}x{height}")
        assert not any("/hedge-plan" in url for url in requests)
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
