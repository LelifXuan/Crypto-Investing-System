"""Browser plugin not available: repository Playwright, owned backend only."""

from copy import deepcopy

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_cross_page_consistency import _check
from test_monitoring_canonical_lifecycle import compare
from test_workbench_browser_contract import _monitoring_payload, capture_workbench

from app.services.cross_page_consistency import apply_check_to_monitoring_summary


@pytest.mark.parametrize("viewport", [(2560, 1440), (1280, 800)])
@pytest.mark.parametrize("state", ["completed_wait", "missing", "stale"])
def test_canonical_lifecycle_is_rendered_without_false_background_wait(base_url, viewport, state):
    payload = deepcopy(_monitoring_payload())
    _, strategy, _ = _check(daily="WAIT", four_hour="LONG")
    strategy["trade_decision"] = {
        "side": "NONE",
        "permission": "observe",
        "primary_reason": {"message": "日线仍在区间，等待实体收线突破。"},
    }
    if state == "missing":
        strategy = {}
    elif state == "stale":
        strategy["timeframe_stack"][0]["freshness"] = "usable_stale"
    summary = payload["terminal_summary"]
    # The older visual fixture uses a display label (中性偏多), while the
    # engine's directional contract uses 偏多. Keep the market contract explicit.
    summary["technical_bias"] = "偏多"
    original_modules = deepcopy(summary["module_scores"])
    payload["terminal_summary"] = apply_check_to_monitoring_summary(
        summary, compare(summary, strategy), strategy
    )
    assert payload["terminal_summary"]["module_scores"] == original_modules
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        install_retained_monitoring(page)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        def route_api(route):
            if "/monitoring/dashboard" in route.request.url:
                route.fulfill(json=payload)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", route_api)
        response = page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        assert response.status == 200
        card = page.locator(".terminal-summary-card")
        if state == "completed_wait":
            expect(card.locator(".terminal-summary-headline")).to_have_text(
                "BTC 日线暂无明确交易方向。"
            )
            expect(card).to_contain_text("日线仍在区间")
            expect(card).not_to_contain_text("等待后台更新")
            expect(card.locator(".terminal-summary-guidance")).to_have_count(0)
        else:
            expect(card.locator(".terminal-summary-headline")).to_contain_text("等待后台更新")
            expect(card).not_to_contain_text("日线仍在区间")
        expect(card.locator(".terminal-summary-vote")).to_have_count(6)
        capture_workbench(page, f"canonical-{state}-{viewport[0]}")
        guide = page.locator(".page-guide-fab")
        if guide.count():
            guide.click()
            capture_workbench(page, f"canonical-guide-{state}-{viewport[0]}")
            guide.click()
        navigate_with_sidebar(page, "知识百科")
        navigate_with_sidebar(page, "监控总览")
        expect(card.locator(".terminal-summary-headline")).to_have_text(
            payload["terminal_summary"]["headline"]
        )
        assert not errors
        browser.close()
