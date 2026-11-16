"""The official schedule link must point to the verified official schedule."""

from datetime import UTC, datetime, timedelta

from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api


def test_official_schedule_link_does_not_relabel_an_unrelated_source(base_url):
    future = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    items = [
        {
            "event_id": "cpi",
            "event_key": "us_cpi",
            "title": "美国 CPI",
            "scheduled_at": future,
            "status": "scheduled",
            "source_ref": "https://example.org/article",
            "payload_json": {
                "provenance": {
                    "schedule_verified": True,
                    "schedule_source": "https://www.bls.gov/schedule/news_release/cpi.htm",
                }
            },
        },
        {
            "event_id": "unverified",
            "event_key": "other",
            "title": "来源待核验",
            "scheduled_at": future,
            "status": "scheduled",
            "source_ref": "https://example.org/not-official",
            "payload_json": {},
        },
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )

        def respond(route):
            if "/macro/calendar" in route.request.url:
                route.fulfill(json=items)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", respond)
        page.goto(base_url + "/macro-calendar-page", wait_until="domcontentloaded")
        row = page.locator("#macro-calendar-detail tr").filter(has_text="美国 CPI")
        expect(row.get_by_role("link", name="官方排期")).to_have_attribute(
            "href", "https://www.bls.gov/schedule/news_release/cpi.htm"
        )
        unknown = page.locator("#macro-calendar-detail tr").filter(has_text="来源待核验")
        expect(unknown.get_by_role("link", name="官方排期")).to_have_count(0)
        assert not errors
        browser.close()
