"""An old strategy page must not restart polling after a new mount."""

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_strategy_scan_refresh import partial_scan
from test_workbench_browser_contract import BASE_URL, capture_workbench


@pytest.mark.parametrize("first_state, wait_ms", [("warming", 6500), ("failure", 3200)])
def test_old_poll_or_retry_stops_when_the_page_is_left_and_reopened(first_state, wait_ms):
    calls = []
    ready = partial_scan()
    for cell in ready["matrix"]:
        cell.update(cache_state="fresh", direction="WAIT", qualified=False)
    ready.update(ranked=[], cache_meta={"source": "published"})
    initial_requests = 1 if first_state == "warming" else 2

    def route_api(route):
        if "/strategy/scan" in route.request.url:
            calls.append(route.request.url)
            if len(calls) == 1 and first_state == "warming":
                route.fulfill(
                    json={"matrix": [], "ranked": [], "cache_meta": {"source": "warming"}}
                )
            elif len(calls) <= initial_requests and first_state == "failure":
                route.fulfill(status=503, json={"detail": "fixture failure"})
            else:
                route.fulfill(json=ready)
        else:
            fixture_api(route)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/strategy-page")
        page.wait_for_function("document.querySelector('#strategy-scan-matrix')")
        expected_message = "正在扫描机会" if first_state == "warming" else "扫描超时，正在重试"
        expect(page.locator("#strategy-scan-matrix")).to_contain_text(
            expected_message, timeout=5000
        )
        assert len(calls) == initial_requests
        navigate_with_sidebar(page, "知识百科")
        page.wait_for_url("**/knowledge-page")
        expect(page.locator(".knowledge-hero")).to_be_visible()
        navigate_with_sidebar(page, "机会扫描")
        page.wait_for_url("**/strategy-page")
        expect(page.locator(".scan-cell-wait")).to_have_count(15, timeout=8000)
        assert len(calls) == initial_requests + 1
        page.wait_for_timeout(wait_ms)
        capture_workbench(page, f"strategy-old-{first_state}-lifecycle")
        assert len(calls) == initial_requests + 1, (
            f"old {first_state} loop sent another request after remount"
        )
        assert not errors
        browser.close()
