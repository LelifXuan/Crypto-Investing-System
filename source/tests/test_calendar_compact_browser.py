"""Calendar facts are readable in place, without a duplicate detail sidebar."""

from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, capture_workbench


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_calendar_time_source_missing_release_and_date_only_are_distinct(width, height):
    now = datetime.now(UTC)
    past = (now - timedelta(days=1)).isoformat()
    future = (now + timedelta(days=2)).isoformat()
    items = [
        {"event_id": "old", "title": "已过期的排期", "scheduled_at": past},
        {"event_id": "next", "title": "美国 CPI", "scheduled_at": future},
        {
            "event_id": "date-only",
            "title": "FOMC 会议结束日（时刻待核验）",
            "scheduled_at": future,
            "payload_json": {"local_date": future[:10], "provenance": {"time_precision": "date"}},
        },
    ]
    for item in items:
        item.update(
            event_key="us_cpi", status="scheduled", source_ref="https://www.bls.gov/schedule/"
        )

    def route_api(route):
        if "/macro/calendar" in route.request.url:
            route.fulfill(json=items)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        response = page.goto(BASE_URL + "/macro-calendar-page", wait_until="domcontentloaded")
        assert response.status == 200 and "宏观日历" in page.title()
        expect(page.locator('[data-macro-records="scheduled"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        page.locator('[data-macro-records="all"]').click()
        rows = page.locator("#macro-calendar-detail tr[data-macro-release-state]")
        expect(rows).to_have_count(3)
        # Sample both rectangles in the same frame: the shared content entrance
        # animation otherwise moves the table between two Playwright RPCs.
        geometry = page.locator("#macro-calendar-detail").evaluate("""table => {
            const header = table.querySelector('thead').getBoundingClientRect();
            const first = table.querySelector('tbody tr').getBoundingClientRect();
            return {headerBottom: header.bottom, rowTop: first.top};
        }""")
        assert geometry["rowTop"] >= geometry["headerBottom"] - 1
        expect(rows.first).to_contain_text("尚未收录发布值")
        expect(rows.nth(1)).to_contain_text("等待发布")
        expect(rows.nth(2)).to_contain_text("仅有日期，未收录发布时间")
        expect(page.locator("#macro-calendar-detail")).not_to_contain_text("时刻待核验")
        expect(page.locator("#macro-calendar-detail thead")).to_contain_text("UTC")
        assert page.get_by_role("link", name="官方排期").count() == 3
        source = page.get_by_role("link", name="官方排期").first
        assert (
            source.evaluate("""el => {
          const event = new KeyboardEvent('keydown', {key:'Enter',bubbles:true,cancelable:true});
          el.dispatchEvent(event); return event.defaultPrevented;
        }""")
            is False
        )
        rows.first.press("Enter")
        assert page.locator(".workbench-inspector").count() == 0
        page.keyboard.press("Escape")
        assert "inspect=" not in page.url
        page.locator("#macro-calendar-toggle").click()
        expect(page.locator(".calendar-grid")).to_be_visible()
        page.evaluate("scrollTo(0,0)")
        capture_workbench(page, f"calendar-full-width-{width}x{height}")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert errors == []
        browser.close()
