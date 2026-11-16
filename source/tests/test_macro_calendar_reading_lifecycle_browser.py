"""Automatic calendar updates must preserve the reader's place and choices."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, capture_workbench


def events():
    return [
        {
            "event_id": f"event-{index}",
            "event_key": f"series-{index}",
            "title": title,
            "scheduled_at": f"2026-10-29T0{index + 1}:00:00Z",
            "status": "scheduled",
            "source_ref": "https://www.bls.gov/schedule/",
        }
        for index, title in enumerate(["美国 CPI", "美国就业", "美国 PCE"])
    ]


class CalendarInput:
    def __init__(self):
        self.items = events()
        self.reads = 0
        self.failure = False
        self.hold = False
        self.pending = []

    def route(self, route):
        if "/macro/calendar" not in route.request.url:
            fixture_api(route)
            return
        self.reads += 1
        if self.hold:
            self.pending.append(route)
        elif self.failure:
            route.fulfill(status=503, json={"detail": "fixture temporarily unavailable"})
        else:
            route.fulfill(json=deepcopy(self.items))


@pytest.fixture
def calendar_page():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        page.clock.set_fixed_time(datetime(2026, 10, 29, tzinfo=UTC))
        data = CalendarInput()
        failures = []
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.route("**/api/v1/**", data.route)
        page.goto(BASE_URL + "/macro-calendar-page", wait_until="domcontentloaded")
        expect(page.locator("tr[data-workbench-selectable]").first).to_be_visible()
        yield page, data
        assert failures == []
        browser.close()


def reread(page):
    with page.expect_response(lambda response: "/macro/calendar" in response.url):
        page.evaluate("dispatchEvent(new Event('online'))")


def pending_filter(page):
    return page.locator('[data-macro-records="scheduled"]')


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
@pytest.mark.parametrize("change", ["published", "expired", "removed"])
def test_pending_change_keeps_filter_and_continues_at_neighbour(
    calendar_page, width, height, change
):
    page, data = calendar_page
    page.set_viewport_size({"width": width, "height": height})
    rows = page.locator("tr[data-workbench-selectable]")
    original = page.get_by_role("button", name="查看 美国 CPI 上下文", exact=True)
    neighbour = page.get_by_role("button", name="查看 美国就业 上下文", exact=True)
    rows.first.press("Enter")
    expect(rows.first).to_have_attribute("data-workbench-related", "selected")
    if change == "published":
        data.items[0].update(
            status="released", actual_value_num="0", consensus_value_num="0", surprise_num="0"
        )
    elif change == "expired":
        page.clock.set_fixed_time(datetime(2026, 10, 29, 1, 30, tzinfo=UTC))
    else:
        data.items.pop(0)
    reread(page)
    expect(original).to_be_hidden()
    expect(pending_filter(page)).to_have_attribute("aria-pressed", "true")
    expect(neighbour).to_be_focused()
    assert "inspect=" not in page.url
    neighbour.press("Enter")
    expect(neighbour).to_have_attribute("data-workbench-related", "selected")
    page.keyboard.press("Escape")
    expect(neighbour).to_be_focused()
    capture_workbench(page, f"calendar-{change}-neighbour-{width}")


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_focus_source_and_month_pan_survive_new_input(calendar_page, width, height):
    page, data = calendar_page
    page.set_viewport_size({"width": width, "height": height})
    page.get_by_role("button", name="展开日历", exact=True).click()
    scroll = page.locator(".calendar-month-scroll")
    scroll.evaluate("element => element.scrollLeft=200")
    offset = scroll.evaluate("element => element.scrollLeft")
    row = page.locator("tr[data-workbench-selectable]").first
    source = row.get_by_role("link", name="官方排期")
    source.focus()
    data.items[1]["title"] = '美国就业 "修订" <终值> & 确认'
    reread(page)
    updated = page.locator("tr[data-workbench-selectable]").nth(1)
    expect(updated).to_contain_text('"修订" <终值> & 确认')
    expect(updated).to_have_attribute("aria-label", '查看 美国就业 "修订" <终值> & 确认 上下文')
    expect(source).to_be_focused()
    assert scroll.evaluate("element => element.scrollLeft") == offset
    expect(page.locator("#macro-calendar-body")).to_be_visible()
    assert (
        source.evaluate("""element => {
      const event=new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true});
      element.dispatchEvent(event); return event.defaultPrevented;
    }""")
        is False
    )
    assert "inspect=" not in page.url
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth+1")
    capture_workbench(page, f"calendar-source-focus-{width}")


def test_inflight_update_does_not_pull_focus_back_from_navigation(calendar_page):
    page, data = calendar_page
    row = page.locator("tr[data-workbench-selectable]").first
    row.press("Enter")
    data.items.pop(0)
    data.hold = True
    with page.expect_request(lambda request: "/macro/calendar" in request.url):
        page.evaluate("dispatchEvent(new Event('online'))")
    destination = page.locator('a[data-page-link="monitoring-overview"]')
    destination.focus()
    assert len(data.pending) == 1
    data.pending.pop().fulfill(json=data.items)
    expect(page.locator("tr[data-workbench-selectable]")).to_have_count(2)
    expect(destination).to_be_focused()
    expect(pending_filter(page)).to_have_attribute("aria-pressed", "true")
    assert "inspect=" not in page.url


def test_empty_pending_list_restores_filter_then_keeps_explicit_all(calendar_page):
    page, data = calendar_page
    page.locator("tr[data-workbench-selectable]").first.press("Enter")
    for item in data.items:
        item["status"] = "released"
    reread(page)
    expect(pending_filter(page)).to_have_attribute("aria-pressed", "true")
    expect(pending_filter(page)).to_be_focused()
    expect(page.locator(".macro-filter-empty")).to_be_visible()
    assert "inspect=" not in page.url
    all_records = page.locator('[data-macro-records="all"]')
    all_records.click()
    data.items[0]["actual_value_num"] = "0"
    reread(page)
    expect(all_records).to_have_attribute("aria-pressed", "true")
    expect(all_records).to_be_focused()
    expect(page.locator(".macro-filter-empty")).to_be_hidden()
    expect(page.locator("tr[data-workbench-selectable]").first.locator("td").nth(2)).to_have_text(
        "0"
    )


def test_month_keyboard_repeats_keep_focus_and_same_input_keeps_nodes(calendar_page):
    page, data = calendar_page
    page.get_by_role("button", name="展开日历", exact=True).click()
    next_month = page.get_by_role("button", name="查看下个月", exact=True)
    next_month.focus()
    for month in ["2026 年 11月", "2026 年 12月", "2027 年 1月"]:
        next_month.press("Enter")
        expect(page.locator(".calendar-current-month")).to_have_text(month)
        expect(next_month).to_be_focused()
    page.evaluate("window.calendarFocusNode=document.activeElement")
    for _ in range(4):
        reread(page)
    assert page.evaluate("document.activeElement===window.calendarFocusNode")
    expect(page.locator(".calendar-current-month")).to_have_text("2027 年 1月")
    assert data.reads == 5  # Initial read plus four automatic reads; month changes use the cache.


def test_read_failure_keeps_existing_selection_and_focus(calendar_page):
    page, data = calendar_page
    row = page.locator("tr[data-workbench-selectable]").first
    row.press("Enter")
    selected_url = page.url
    data.failure = True
    reread(page)
    expect(page.locator(".macro-read-status")).to_be_visible()
    expect(row).to_be_focused()
    expect(row).to_have_attribute("data-workbench-related", "selected")
    assert page.url == selected_url
    data.failure = False
    data.items[1]["title"] = "就业排期核对完成"
    reread(page)
    expect(page.locator(".macro-read-status")).to_have_count(0)
    expect(row).to_be_focused()
    expect(row).to_have_attribute("data-workbench-related", "selected")
    assert page.url == selected_url
