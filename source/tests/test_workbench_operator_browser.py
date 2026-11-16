from datetime import datetime, timezone

import pytest
from inspector_component_fixture import mount_inspector_fixture
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, _json, capture_workbench


def operator_api(route):
    if "/macro/calendar" in route.request.url:
        _json(
            route,
            [
                {
                    "event_id": f"operator-{key}",
                    "event_key": key,
                    "title": title,
                    "scheduled_at": "2026-08-29T12:30:00Z",
                    "status": "released",
                    "actual_value_num": 2.8,
                    "consensus_value_num": 2.9,
                }
                for key, title in [("us_cpi", "美国 CPI"), ("us_payroll", "美国非农就业")]
            ],
        )
    else:
        fixture_api(route)


@pytest.mark.parametrize("width", [2560, 1100, 800, 390])
def test_macro_rows_select_without_duplicate_inspector(width: int) -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.clock.set_fixed_time(datetime(2026, 8, 30, tzinfo=timezone.utc))
        page.route("**/api/v1/**", operator_api)
        page.goto(f"{BASE_URL}/macro-calendar-page")
        target = page.locator("tr[data-workbench-selectable]").first
        expect(target).to_be_hidden()
        page.locator('[data-macro-records="all"]').click()
        expect(target).to_be_visible()
        target.press("Enter")
        assert target.get_attribute("data-workbench-related") == "selected"
        assert page.locator("#macro-inspector, .workbench-inspector-pin").count() == 0
        assert "inspect=" in page.url
        page.keyboard.press("Escape")
        assert "inspect=" not in page.url
        assert page.evaluate("document.body.style.overflow") != "hidden"
        capture_workbench(page, f"macro-table-{width}")
        browser.close()


def test_url_restore_preview_popstate_and_invalid() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.route("**/api/v1/**", fixture_api)
        page.goto(f"{BASE_URL}/knowledge-page?keep=yes&inspect=fixture:funding#context")
        page.locator(".knowledge-hero").wait_for()
        mount_inspector_fixture(page)
        inspector = page.locator("#component-inspector")
        inspector.wait_for()
        assert "keep=yes" in page.url and page.url.endswith("#context")
        page.locator("#component-preview").hover()
        assert (
            page.evaluate("new URL(location.href).searchParams.get('inspect')") == "fixture:funding"
        )
        page.keyboard.press("Escape")
        assert "inspect=" not in page.url
        page.evaluate(
            "history.pushState({...history.state, custom: 42}, '', "
            "'?keep=yes&inspect=fixture:funding#context'); "
            "dispatchEvent(new PopStateEvent('popstate', {state:history.state}))"
        )
        inspector.wait_for()
        assert page.evaluate("history.state.custom") == 42
        page.evaluate(
            "history.pushState(history.state, '', '?inspect=missing'); "
            "dispatchEvent(new PopStateEvent('popstate', {state:history.state}))"
        )
        assert inspector.is_hidden()
        assert "inspect=" not in page.url
        assert page.locator(".workbench-recovery-note").is_visible()
        page.evaluate("inspectorComponentFixture.destroy()")
        browser.close()


@pytest.mark.parametrize(
    "route_path,object_id,selector",
    [
        ("btc-derivatives-page", "btc:metric:funding", "#btc-workbench-inspector"),
        ("macro-calendar-page", "macro:day:current", "#macro-inspector"),
    ],
)
def test_other_pages_restore_current_registry(route_path, object_id, selector) -> None:
    from urllib.parse import quote

    macro_day = datetime.now(timezone.utc).date().isoformat()
    if route_path == "macro-calendar-page":
        object_id = f"macro:day:{macro_day}"

    def route_api(route):
        url = route.request.url
        if "/market-events/supply-event-calendar" in url:
            _json(route, {"items": [], "coverage": []})
        elif "/marketevents" in url:
            _json(
                route,
                [
                    {
                        "event_id": "url-event",
                        "title": "URL event",
                        "summary": "Real fixture summary",
                        "source": "fixture",
                        "category": "macro",
                        "ts_event": "2026-08-29T02:00:00Z",
                        "instrument_ids": ["btc-usdt-perp"],
                        "payload_json": {},
                    }
                ],
            )
        elif "/macro/calendar" in url:
            _json(
                route,
                [
                    {
                        "event_id": "macro-url",
                        "event_key": "us_cpi",
                        "title": "美国 CPI",
                        "scheduled_at": f"{macro_day}T12:30:00Z",
                        "status": "released",
                        "actual_value_num": 2.8,
                        "consensus_value_num": 2.9,
                    }
                ],
            )
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/{route_path}?inspect={quote(object_id)}")
        if route_path == "macro-calendar-page":
            page.locator("#macro-calendar-toggle").click()
            page.locator('.calendar-day[data-workbench-related="selected"]').wait_for()
            assert page.locator("#macro-inspector").count() == 0
            page.keyboard.press("Escape")
            assert "inspect=" not in page.url
            browser.close()
            return
        page.locator(".btc-direction-overview").wait_for()
        assert page.locator(selector).count() == 0
        assert "inspect=" not in page.url
        assert page.locator(".workbench-recovery-note").count() == 0
        browser.close()


def test_resize_keyboard_persistence_and_route_abort() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.route("**/api/v1/**", fixture_api)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{BASE_URL}/knowledge-page")
        page.locator(".knowledge-hero").wait_for()
        mount_inspector_fixture(page)
        page.locator("#component-open").press("Enter")
        handle = page.get_by_role("separator", name="调整详情宽度")
        handle.press("Home")
        assert handle.get_attribute("aria-valuenow") == "320"
        capture_workbench(page, "resize-min")
        handle.press("ArrowLeft")
        assert handle.get_attribute("aria-valuenow") == "328"
        handle.press("Shift+ArrowLeft")
        assert handle.get_attribute("aria-valuenow") == "360"
        handle.press("End")
        assert handle.get_attribute("aria-valuenow") == "520"
        capture_workbench(page, "resize-max")
        page.set_viewport_size({"width": 1200, "height": 900})
        page.wait_for_function(
            "document.querySelector('[role=separator]').getAttribute('aria-valuenow') === '504'"
        )
        assert page.evaluate("localStorage.getItem('cis.workbench.inspector.width.v1')") == "520"
        page.set_viewport_size({"width": 1100, "height": 800})
        handle.wait_for(state="hidden")
        page.set_viewport_size({"width": 2560, "height": 1440})
        handle.wait_for()
        page.wait_for_function(
            "document.querySelector('[role=separator]').getAttribute('aria-valuenow') === '520'"
        )
        box = handle.bounding_box()
        page.mouse.move(box["x"] + 4, box["y"] + 20)
        page.mouse.down()
        page.mouse.move(box["x"] + 84, box["y"] + 20)
        page.wait_for_timeout(100)
        assert int(handle.get_attribute("aria-valuenow")) == 440
        page.evaluate("inspectorComponentFixture.destroy()")
        page.get_by_role("link", name="监控总览", exact=True).dispatch_event("click")
        page.wait_for_url("**/monitoring-page", wait_until="commit")
        page.locator(".macro-layer-card").first.wait_for()
        page.mouse.up()
        assert page.get_by_role("separator").count() == 0
        assert page.evaluate("document.body.style.overflow") != "hidden"
        if page.locator("#reference-tools-body").is_hidden():
            page.locator('[data-shell-action="toggle-tools"]').click()
        page.get_by_role("link", name="知识百科", exact=True).click()
        page.locator(".knowledge-hero").wait_for()
        mount_inspector_fixture(page)
        page.locator("#component-open").press("Enter")
        assert page.get_by_role("separator").get_attribute("aria-valuenow") == "520"
        assert not errors
        page.evaluate("inspectorComponentFixture.destroy()")
        browser.close()
