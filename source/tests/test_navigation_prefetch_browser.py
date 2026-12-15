"""A reading page stays scoped; navigation intent warms code without market reads."""

from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import analysis_payload, capture_errors
from test_workbench_browser_contract import BASE_URL, _btc_payload, capture_workbench


def install_reading_fixture(page, requests):
    def respond(route):
        request = route.request
        path = urlsplit(request.url).path
        requests.append((request.method, path))
        if path == "/api/v1/analysis/bundle":
            data = analysis_payload(62)
        elif path == "/api/v1/btc-derivatives/dashboard":
            # An empty acknowledgement triggers recovery and never renders a dashboard.
            data = _btc_payload()
        elif path == "/api/v1/macro/calendar":
            data = []
        elif path == "/api/v1/precompute/hint":
            data = {"status": "disabled", "queued_keys": []}
        else:
            data = {"status": "ok"}
        route.fulfill(json=data)

    page.route("**/api/v1/**", respond)


@pytest.mark.parametrize("idle_callback", [True, False])
@pytest.mark.parametrize(
    "route,selector,expected_paths",
    [
        ("knowledge-page", ".knowledge-hero", set()),
        # 2026-11-22：macro-calendar-page 已随 P10 退役（307 → /context）。
        # 换用同等形态的在役页：自带自动读取、且不应预取未访问页的代码。
        ("btc-derivatives-page", "#btc-direction-title", {"/api/v1/btc-derivatives/dashboard"}),
    ],
)
def test_reading_does_not_fetch_or_import_unvisited_pages(
    idle_callback, route, selector, expected_paths
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        if not idle_callback:
            page.add_init_script("delete window.requestIdleCallback")
        # Exercise both idle scheduling and its old timer fallback without
        # waiting a minute or firing the page's legitimate automatic reader.
        page.clock.install(time=1790596800000)
        requests, modules = [], []
        page.on(
            "request",
            lambda r: modules.append(urlsplit(r.url).path) if "/static/pages/" in r.url else None,
        )
        install_reading_fixture(page, requests)
        errors = capture_errors(page)
        response = page.goto(BASE_URL + "/" + route)
        assert response.status == 200
        expect(page.locator(selector)).to_be_visible()
        page.wait_for_function("!document.body.classList.contains('is-page-loading')")
        page.clock.run_for(22000)
        assert {path for _, path in requests} == expected_paths
        assert all(method == "GET" for method, _ in requests)
        # Only the visited page's own module graph may load. btc-derivatives pulls
        # its two chart/history helpers; no *other* page module may be prefetched.
        module_set = set(modules)
        assert all(path.startswith("/static/pages/") for path in module_set)
        assert "/static/pages/knowledge.js" in module_set or route != "knowledge-page"
        visited = "knowledge.js" if route == "knowledge-page" else "btc_derivatives.js"
        assert "/static/pages/" + visited in module_set
        foreign = {
            path
            for path in module_set
            if path not in {"/static/pages/" + visited}
            and not path.endswith(("btcChartScope.js", "btcHistory.js"))
        }
        assert not foreign, f"unvisited page modules prefetched: {sorted(foreign)}"
        assert not errors
        browser.close()


@pytest.mark.parametrize("intent", ["pointer", "keyboard"])
def test_navigation_intent_loads_code_only_and_history_still_mounts_the_target(intent):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        requests, modules = [], []
        page.on("request", lambda r: modules.append(urlsplit(r.url).path))
        install_reading_fixture(page, requests)
        errors = capture_errors(page)
        page.goto(BASE_URL + "/knowledge-page")
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.wait_for_function("!document.body.classList.contains('is-page-loading')")
        link = page.locator('.app-sidebar [data-page-link="market-analysis"]')
        with page.expect_response(lambda r: "/static/pages/analysis.js" in r.url):
            if intent == "pointer":
                link.hover()
            else:
                link.focus()
        page.wait_for_function("Boolean(window.Chart)")
        assert requests == []  # Code readiness does not start market collection.
        assert "/static/pages/analysis.js" in modules
        assert not any("/static/pages/strategy" in url for url in modules)
        assert page.url.endswith("/knowledge-page")
        expect(page.locator(".knowledge-hero")).to_be_visible()

        if intent == "pointer":
            link.click()
        else:
            link.press("Enter")
        expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)
        expect(page.locator(".knowledge-hero")).to_have_count(0)
        assert ("GET", "/api/v1/analysis/bundle") in requests
        assert page.url.endswith("/indicators-page")
        page.wait_for_function("!document.body.classList.contains('is-page-loading')")
        capture_workbench(page, "navigation-intent-" + intent)
        page.go_back()
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.wait_for_function("!document.body.classList.contains('is-page-loading')")
        page.go_forward()
        expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)
        assert page.url.endswith("/indicators-page")
        assert not errors
        browser.close()
