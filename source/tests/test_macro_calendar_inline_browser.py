"""Calendar cells expose every event without hovering or truncating busy days."""

from datetime import UTC, datetime

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import capture_workbench


def calendar_items():
    def item(key, title, at, **values):
        return (
            dict(
                event_id=key,
                event_key=key,
                title=title,
                scheduled_at=at,
                status="scheduled",
                payload_json={},
            )
            | values
        )

    return [
        item("utc-edge", "跨时区边界事件", "2026-10-01T00:15:00Z"),
        item(
            "cpi",
            "美国CPI同比",
            "2026-10-09T12:30:00Z",
            status="released",
            actual_value_num="3.1",
            consensus_value_num="3.0",
            previous_value_num="2.9",
            surprise_num="0.1",
        ),
        item(
            "zero",
            "零值发布",
            "2026-10-16T12:30:00Z",
            status="released",
            actual_value_num="0",
            consensus_value_num="0",
            previous_value_num="0",
            surprise_num="0",
        ),
        item(
            "date-only",
            "FOMC会议结束日（时刻待核验）",
            "2026-10-28T00:00:00Z",
            payload_json={"provenance": {"time_precision": "date"}},
        ),
        *[
            item(
                f"busy-{index}",
                f"同日事件{index}：美国核心PCE <终值> & 修订",
                f"2026-10-29T{12 + index:02}:30:00Z",
                actual_value_num="99.99",  # Unreleased values must stay hidden.
            )
            for index in range(5)
        ],
        item("next-month", "下月非农就业", "2026-11-01T00:30:00Z"),
    ]


@pytest.mark.parametrize(
    "width,height,timezone",
    [(2560, 1440, "UTC"), (1280, 800, "Asia/Shanghai"), (768, 1024, "America/Los_Angeles")],
)
def test_events_are_readable_in_date_cells_before_hover(base_url, width, height, timezone):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height},
            timezone_id=timezone,
            reduced_motion="reduce",
        )
        page.clock.set_fixed_time(datetime(2026, 10, 15, 10, tzinfo=UTC))
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

        def respond(route):
            if "/macro/calendar" in route.request.url:
                route.fulfill(json=calendar_items())
            else:
                fixture_api(route)

        page.route("**/api/v1/**", respond)
        response = page.goto(f"{base_url}/macro-calendar-page", wait_until="domcontentloaded")
        assert response.status == 200 and "宏观日历" in page.title()
        page.get_by_role("button", name="展开日历", exact=True).click()
        page.mouse.move(0, 0)
        grid = page.locator("#macro-calendar-body")
        expect(grid.locator(".calendar-event")).to_have_count(9)
        expect(grid.locator(".calendar-dot, .calendar-more, .tooltip-bubble")).to_have_count(0)
        assert grid.locator(".calendar-month-scroll").evaluate("""e => {
          const cell=e.querySelector('.calendar-day:not(.is-empty)').getBoundingClientRect();
          return cell.width>=140 && e.getBoundingClientRect().right<=innerWidth;
        }""")
        first = grid.locator('[data-workbench-id="macro:day:2026-10-01"]')
        expect(first).to_contain_text("跨时区边界事件")
        expect(first).to_contain_text("00:15 UTC")
        cpi = grid.locator('[data-calendar-event-id="cpi"]')
        expect(cpi).to_contain_text("美国CPI同比")
        expect(cpi).to_contain_text("12:30 UTC")
        expect(cpi).to_contain_text("已发布")
        expect(cpi.locator("dd")).to_have_text(["3.1", "3", "2.9"])
        expect(cpi).to_contain_text("高于预期 +0.1")
        zero = grid.locator('[data-calendar-event-id="zero"]')
        expect(zero.locator("dd")).to_have_text(["0", "0", "0"])
        expect(zero).to_contain_text("符合预期 0")
        date_only = grid.locator('[data-calendar-event-id="date-only"]')
        expect(date_only).to_contain_text("时间待定")
        expect(date_only).not_to_contain_text("00:00")
        expect(date_only).not_to_contain_text("时刻待核验")
        busy = grid.locator('[data-workbench-id="macro:day:2026-10-29"]')
        expect(busy.locator(".calendar-event")).to_have_count(5)
        expect(busy).not_to_contain_text("99.99")
        expect(busy).to_contain_text("美国核心PCE <终值> & 修订")
        expect(busy.locator(".calendar-event-title > *")).to_have_count(0)
        assert grid.locator(".calendar-event").evaluate_all("""events => events.every(e => {
          const day=e.closest('.calendar-day').getBoundingClientRect();
          const box=e.getBoundingClientRect();
          return e.scrollWidth<=e.clientWidth && e.scrollHeight<=e.clientHeight
            && box.right<=day.right && box.bottom<=day.bottom;
        })""")
        capture_workbench(page, f"macro-calendar-inline-{width}x{height}")
        if width < 1400:
            scroll = grid.locator(".calendar-month-scroll")
            scroll.evaluate("e => e.scrollLeft=e.scrollWidth")
            assert scroll.evaluate("e => e.scrollLeft>0")
            capture_workbench(page, f"macro-calendar-inline-scrolled-{width}x{height}")
            scroll.evaluate("e => e.scrollLeft=0")
        page.get_by_role("button", name="查看下个月", exact=True).click()
        expect(grid.locator(".calendar-current-month")).to_have_text("2026 年 11月")
        expect(grid.locator(".calendar-event-title")).to_have_text("下月非农就业")
        page.get_by_role("button", name="查看上个月", exact=True).click()
        expect(grid.locator(".calendar-event")).to_have_count(9)
        page.get_by_role("button", name="收起日历", exact=True).click()
        expect(grid).to_be_hidden()
        page.get_by_role("button", name="展开日历", exact=True).click()
        expect(grid.locator('[data-calendar-event-id="cpi"]')).to_be_visible()
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        assert not errors
        browser.close()
