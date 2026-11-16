"""A late gold snapshot cannot overwrite a page that the user has left."""

import pytest
from playwright.sync_api import expect, sync_playwright


@pytest.mark.parametrize("entry", ["cold", "spa"])
def test_gold_pending_request_is_cancelled_when_navigating_away(base_url, tmp_path, entry):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            # Simulate a source that ignores cancellation and returns late.
            page.add_init_script(
                """(() => {
                  const original = window.fetch.bind(window);
                  window.goldRequests = [];
                  window.fetch = (input, init = {}) => {
                    if (!String(input?.url || input).includes('/gold/workbench')) {
                      return original(input, init);
                    }
                    return new Promise(resolve => {
                      const request = {
                        aborted: false,
                        finish: () => resolve(new Response(
                          JSON.stringify({snapshot: {status: 'ready'}}),
                          {headers: {'Content-Type': 'application/json'}}
                        )),
                      };
                      init.signal?.addEventListener('abort', () => request.aborted = true);
                      window.goldRequests.push(request);
                    });
                  };
                })();"""
            )
            start = "gold-allocation-page" if entry == "cold" else "knowledge-page"
            page.goto(f"{base_url}/{start}", wait_until="domcontentloaded")
            if entry == "spa":
                page.locator(".knowledge-sections").wait_for(timeout=30000)
                page.locator('[data-page-link="gold-allocation"]').click()
            page.wait_for_function("window.goldRequests.length === 1", timeout=30000)
            page.locator('[data-page-link="knowledge-base"]').click()
            expect(page.locator(".knowledge-sections")).to_be_visible(timeout=10000)
            page.wait_for_function("window.goldRequests[0].aborted", timeout=5000)
            page.evaluate("window.goldRequests[0].finish()")
            page.wait_for_timeout(300)
            expect(page.locator(".knowledge-sections")).to_be_visible()
            assert page.locator(".gold-workbench-grid").count() == 0

            # A return visit must own a fresh request and cancellation signal.
            # The fake fetch deliberately ignores abort; discard any response
            # it may have contributed before exercising another cold read.
            page.evaluate("""async () => {
              (await import('/static/core/api.js')).invalidateCache('/gold/workbench');
            }""")
            page.locator('[data-page-link="gold-allocation"]').click()
            page.wait_for_function("window.goldRequests.length === 2", timeout=30000)
            page.locator('[data-page-link="knowledge-base"]').click()
            expect(page.locator(".knowledge-sections")).to_be_visible(timeout=10000)
            page.wait_for_function("window.goldRequests[1].aborted", timeout=5000)
            page.evaluate("window.goldRequests[1].finish()")
            page.wait_for_timeout(300)
            expect(page.locator(".knowledge-sections")).to_be_visible()
            assert page.locator(".gold-workbench-grid").count() == 0
            assert not errors
            page.screenshot(path=str(tmp_path / f"gold-navigation-{entry}.png"), full_page=True)
        finally:
            browser.close()
