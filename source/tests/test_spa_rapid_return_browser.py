"""A second navigation to the prior page remains valid while a page loads."""

import re

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_strategy_scan_refresh import partial_scan
from test_workbench_browser_contract import BASE_URL, capture_workbench


@pytest.mark.parametrize("cancel_return", [False, True])
def test_clicking_previous_page_during_navigation_is_not_discarded(cancel_return):
    held_modules = []
    ready = partial_scan()
    for cell in ready["matrix"]:
        cell.update(cache_state="fresh", direction="WAIT", qualified=False)
    ready.update(ranked=[], cache_meta={"source": "published"})

    def route_api(route):
        if "/strategy/scan" in route.request.url:
            route.fulfill(json=ready)
        else:
            fixture_api(route)

    def hold_knowledge(route):
        held_modules.append(route)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        page.route("**/static/pages/knowledge.js*", hold_knowledge)
        page.goto(f"{BASE_URL}/strategy-page")
        expect(page.locator(".scan-cell-wait")).to_have_count(15, timeout=8000)
        initial_history = page.evaluate("history.length")
        navigate_with_sidebar(page, "知识百科")
        page.wait_for_url("**/knowledge-page")
        for _ in range(80):
            if held_modules:
                break
            page.wait_for_timeout(50)
        assert held_modules, "knowledge module did not enter the held loading state"
        navigate_with_sidebar(page, "机会扫描")
        expect(page.locator('[data-page-link="ai-strategy"]')).to_have_class(
            re.compile("is-pending")
        )
        if cancel_return:
            navigate_with_sidebar(page, "知识百科")
            expect(page.locator('[data-page-link="ai-strategy"]')).not_to_have_class(
                re.compile("is-pending")
            )
        for route in held_modules:
            route.continue_()
        if cancel_return:
            expect(page.locator(".knowledge-hero")).to_be_visible(timeout=10000)
            page.wait_for_timeout(1000)
            assert page.url.endswith("/knowledge-page")
            assert page.evaluate("history.length") == initial_history + 1
        else:
            page.wait_for_url("**/strategy-page", timeout=10000)
            expect(page.locator(".scan-cell-wait")).to_have_count(15, timeout=8000)
        capture_workbench(page, f"strategy-rapid-return-{cancel_return}")
        assert not errors
        browser.close()


@pytest.mark.parametrize("reselect_target", [False, True])
def test_browser_back_during_navigation_keeps_url_and_rendered_page_aligned(reselect_target):
    held_modules = []
    ready = partial_scan()
    for cell in ready["matrix"]:
        cell.update(cache_state="fresh", direction="WAIT", qualified=False)
    ready.update(ranked=[], cache_meta={"source": "published"})

    def route_api(route):
        if "/strategy/scan" in route.request.url:
            route.fulfill(json=ready)
        else:
            fixture_api(route)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        page.route("**/static/pages/knowledge.js*", lambda route: held_modules.append(route))
        page.goto(f"{BASE_URL}/strategy-page")
        expect(page.locator(".scan-cell-wait")).to_have_count(15, timeout=8000)
        navigate_with_sidebar(page, "知识百科")
        page.wait_for_url("**/knowledge-page")
        for _ in range(80):
            if held_modules:
                break
            page.wait_for_timeout(50)
        assert held_modules
        page.evaluate("history.back()")
        page.wait_for_url("**/strategy-page")
        if reselect_target:
            navigate_with_sidebar(page, "知识百科")
        for route in held_modules:
            route.continue_()
        expect(page.locator("body")).not_to_have_class(re.compile("is-page-loading"), timeout=10000)
        if reselect_target:
            assert page.url.endswith("/knowledge-page")
            expect(page.locator(".knowledge-hero")).to_be_visible(timeout=10000)
            page.evaluate("history.back()")
            page.wait_for_url("**/strategy-page")
        expect(page.locator(".scan-cell-wait")).to_have_count(15, timeout=10000)
        assert page.url.endswith("/strategy-page")
        page.evaluate("history.forward()")
        page.wait_for_url("**/knowledge-page")
        expect(page.locator(".knowledge-hero")).to_be_visible(timeout=10000)
        capture_workbench(page, f"strategy-browser-back-and-forward-{reselect_target}")
        assert not errors
        browser.close()
