"""Pending page data must not hold SPA navigation or overwrite a later visit."""

import time

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, capture_workbench
from test_workspace_chart_zoom_browser import install_payloads


@pytest.mark.parametrize(
    "target,endpoint,selector",
    [
        ("market-context", "/monitoring/macro-overview", ".mc-root"),
        ("trading-workspace", "/structure/tab/bundle", ".tws-root"),
    ],
)
@pytest.mark.parametrize("late_result", ["success", "error"])
def test_navigation_cancels_pending_mount_and_ignores_previous_visit(
    target, endpoint, selector, late_result
):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", fixture_api)
        if target == "trading-workspace":
            install_payloads(page, "crypto")
        page.add_init_script(
            """endpoint => {
          const original = window.fetch;
          window.heldReads = [];
          window.fetch = async (input, options = {}) => {
            const response = await original(input, options);
            if (!String(input?.url || input).includes(endpoint)) return response;
            return new Promise((resolve, reject) => {
              const held = {aborted: options.signal?.aborted || false,
                success: () => resolve(response),
                error: () => reject(new Error('late source failure'))};
              options.signal?.addEventListener('abort', () => { held.aborted = true; });
              window.heldReads.push(held);
            });
          };
        }""".replace("endpoint => {", f"(() => {{ const endpoint = {endpoint!r};")
            + ")();"
        )
        page.goto(BASE_URL + "/knowledge-page", wait_until="domcontentloaded")
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.locator(f'[data-page-link="{target}"]').click()
        page.wait_for_function("window.heldReads.length === 1")
        expect(page.locator(selector)).to_be_attached()
        start = time.perf_counter()
        page.locator('[data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-hero")).to_be_visible(timeout=1500)
        assert time.perf_counter() - start < 1.5
        page.wait_for_function("window.heldReads[0].aborted")
        # History navigation remounts A while the previous A response is still
        # pending. A page-id check alone cannot distinguish these visits.
        page.go_back(wait_until="domcontentloaded")
        page.wait_for_function("window.heldReads.length === 2")
        page.evaluate(f"window.heldReads[0].{late_result}()")
        page.wait_for_timeout(150)
        expect(page.locator("body")).to_have_attribute("data-page", target)
        expect(page.locator(selector)).to_be_attached()
        expect(page.locator(".error-state")).to_have_count(0)
        page.locator('[data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.wait_for_function("window.heldReads[1].aborted")
        page.evaluate("window.heldReads[1].success()")
        page.wait_for_timeout(150)
        expect(page.locator(".knowledge-hero")).to_be_visible()
        assert not errors
        capture_workbench(page, f"cancel-mount-{target}-{late_result}.png")
        browser.close()


def test_late_mount_rejection_does_not_clear_new_controller():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route(
            "**/static/pages/market_context/index.js*",
            lambda route: route.fulfill(
                content_type="text/javascript",
                body="""export function renderPage() {
              document.getElementById('page-root').innerHTML=
                '<div class="mount-test-shell">ready</div>';
              window.mountTests ||= [];
              const state = {unmounted:false}; window.mountTests.push(state);
              return {backgroundMount:true,
                mount:()=>new Promise((resolve,reject)=>{state.reject=reject;}),
                unmount:()=>{state.unmounted=true;}};
            }""",
            ),
        )
        page.goto(BASE_URL + "/knowledge-page", wait_until="domcontentloaded")
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.locator('[data-page-link="market-context"]').click()
        page.wait_for_function("window.mountTests?.length===1")
        page.locator('[data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.locator('[data-page-link="market-context"]').click()
        page.wait_for_function("window.mountTests.length===2")
        page.evaluate("window.mountTests[0].reject(new Error('old mount failure'))")
        page.wait_for_timeout(100)
        expect(page.locator(".mount-test-shell")).to_be_visible()
        page.locator('[data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-hero")).to_be_visible()
        assert page.evaluate("window.mountTests.every(s=>s.unmounted)")
        assert not errors
        browser.close()
