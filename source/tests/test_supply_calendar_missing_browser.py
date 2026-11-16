"""Real API and DOM proof for the built-in HYPE unlock schedule."""

from datetime import UTC, date, datetime

from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import capture_workbench

from app.services.research_supply_schedule import BUILTIN_HYPE_SCHEDULE


def test_fixed_hype_schedule_is_available_without_import_or_paid_api(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        with page.expect_response(
            lambda response: "/market-events/supply-event-calendar" in response.url
        ) as waiting:
            page.goto(f"{base_url}/market-events-page", wait_until="domcontentloaded")
        response = waiting.value
        assert response.status == 200
        payload = response.json()
        hype = [item for item in payload["items"] if item["asset"] == "HYPE"]
        today = datetime.now(UTC).date()
        remaining = [
            item
            for item in BUILTIN_HYPE_SCHEDULE.nodes
            if date.fromisoformat(item.scheduled_date) >= today
        ]
        assert [item["event_at"][:10] for item in hype] == [
            item.scheduled_date for item in remaining
        ]
        assert [item["unlock_quantity"] for item in hype] == [
            str(item.quantity) for item in remaining
        ]
        assert all(item["event_time_precision"] == "day" for item in hype)
        assert all(item["source"] == "用户固定计划 · Tokenomist" for item in hype)
        assert all(item["node_id"].startswith("hype-fixed:") for item in hype)
        assert not any(item["asset"] == "HYPE" for item in payload["coverage"])
        toggle = page.locator(".supply-calendar-toggle")
        if toggle.get_attribute("aria-expanded") == "false":
            toggle.click()
        cards = page.locator(".supply-calendar-node").filter(has_text="HYPE")
        expect(cards).to_have_count(len(remaining))
        if remaining:
            expect(cards.first).to_contain_text("用户固定计划")
        assert not errors
        if remaining:
            cards.first.scroll_into_view_if_needed()
        capture_workbench(page, "hype-fixed-unlock-calendar")
        browser.close()
