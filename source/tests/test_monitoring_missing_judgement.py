"""The real cold API and rendered page must agree on missing macro evidence."""

from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import capture_workbench


def test_cold_macro_api_and_page_never_display_neutral_fifty(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        with page.expect_response(
            lambda response: "/monitoring/macro-overview" in response.url
        ) as waiting:
            page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        response = waiting.value
        payload = response.json()
        assert response.status == 200
        assert payload["data_completeness"]["effective_count"] == 0
        assert payload["status"] == "unavailable"
        assert payload["total_score"] is None
        expect(page.locator(".macro-home-page")).to_be_visible()
        expect(page.locator("[data-home-group]")).to_have_count(5)
        expect(page.locator('[data-macro-key="effr"]').first).to_contain_text("尚无有效观测")
        expect(page.locator(".macro-score-block")).to_have_count(0)
        expect(page.locator(".monitoring-topbar-item")).to_have_count(0)
        expect(page.locator(".monitoring-confidence-chip")).to_have_count(0)
        assert not errors
        capture_workbench(page, "monitoring-no-macro-evidence")
        browser.close()
