"""Only verified complete charts render once the requested snapshot is published."""

from copy import deepcopy

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import capture_workbench


def route_structure_job(page, state):
    page.add_init_script("""localStorage.setItem('terminal.instrument_id', 'hype-usdt-perp');
      localStorage.setItem('terminal.timeframe', '1d');""")

    def route_api(route):
        url = route.request.url
        if "/structure/tab/refresh" in url:
            state["sync_refreshes"] = state.get("sync_refreshes", 0) + 1
            # Regression: the old page would await this expensive POST before
            # painting even though the first bundle already contained prices.
            return
        if "/structure/tab/bundle" in url:
            state["reads"] = state.get("reads", 0) + 1
            payload = deepcopy(structure_payload())
            if state.get("published"):
                if not state.get("same"):
                    payload["snapshot"]["snapshot_version"] = "published-new"
            elif state.get("stale"):
                payload.update(cache_state="stale", is_stale=True)
            else:
                payload.update(snapshot=None, cache_state="missing")
            if state.get("empty") and not state.get("prices_ready"):
                payload["candles"] = []
            if not state.get("published"):
                payload["refresh_task_key"] = "structure-held-job"
            if state.get("changed_candle"):
                payload["candles"][-1]["close"] = "125.5"
            if state.get("upper_pending"):
                payload["higher_timeframe"] = {
                    "timeframe": "1w",
                    "status": "pending",
                    "refresh_task_key": "upper-held",
                }
            route.fulfill(json=payload)
        elif "/precompute/tasks/upper-held" in url:
            state["upper_route"] = route
        elif "/precompute/tasks/structure-held-job" in url:
            state["polls"] = state.get("polls", 0) + 1
            task_status = "completed" if state.get("finished") else "running"
            if state.get("failed"):
                task_status = "error"
            route.fulfill(
                json={"status": task_status, "last_error": "verification source unavailable"}
            )
        elif "/precompute/hint" in url:
            payload = route.request.post_data_json
            if payload.get("current_page") == "market-structure":
                state.setdefault("hints", []).append(payload)
            route.fulfill(json={"status": "deduped", "queued_keys": ["structure-held-job"]})
        else:
            fixture_api(route)

    page.route("**/api/v1/**", route_api)


@pytest.mark.parametrize("outcome", ["success", "error", "no-publication", "leave"])
def test_structure_waits_for_slow_analysis_and_polling_settles(base_url, outcome):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        route_structure_job(page, state)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        response = page.goto(f"{base_url}/structure-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator("#structure-chart-panel .chart-skeleton")).to_be_visible()
        expect(page.locator(".structure-chart-svg")).to_have_count(0)
        expect(page.locator("#structure-summary-panel")).to_have_attribute("aria-busy", "true")
        expect(page.locator("#structure-summary-panel .structure-summary-skeleton")).to_be_visible()
        assert state.get("sync_refreshes", 0) == 0
        with page.expect_request("**/precompute/tasks/structure-held-job*"):
            page.wait_for_timeout(1250)
        capture_workbench(page, f"structure-pending-{outcome}")
        if outcome == "leave":
            # P10 退役（ed1f798）：「监控总览」侧栏入口与 .monitoring-summary-surface
            # 均已下线，改为 /context。本用例要验的是"SPA 离开后停止轮询"，与
            # 目的地是哪一页无关，因此改走现役入口。
            navigate_with_sidebar(page, "环境与事件")
            expect(page.locator("[data-mc-group='timeline']")).to_be_visible()
        else:
            state.update(finished=True, published=outcome == "success", failed=outcome == "error")
            if outcome == "success":
                expect(page.locator("#structure-chart-panel")).to_have_attribute(
                    "data-snapshot-state", "ready"
                )
                expect(page.locator("#structure-chart-panel")).to_have_attribute(
                    "data-snapshot-version", "published-new"
                )
            else:
                expect(page.locator("#structure-chart-panel")).to_contain_text("暂不可用")
                expect(page.locator(".structure-chart-svg, .chart-skeleton")).to_have_count(0)
                expect(page.locator("#structure-summary-panel")).to_have_attribute(
                    "aria-busy", "false"
                )
        polls = state["polls"]
        page.wait_for_timeout(1300)
        assert state["polls"] == polls, "Polling must stop on completion, failure or SPA exit"
        assert errors == []
        assert state.get("sync_refreshes", 0) == 0
        capture_workbench(page, f"structure-prices-first-{outcome}-settled")
        browser.close()


@pytest.mark.parametrize("outcome", ["failed", "same_version", "new"])
def test_structure_stale_is_withheld_until_new_publication(base_url, outcome):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        state = {"stale": True}
        route_structure_job(page, state)
        page.goto(f"{base_url}/structure-page", wait_until="domcontentloaded")
        panel = page.locator("#structure-chart-panel")
        expect(panel).to_have_attribute("data-snapshot-state", "pending")
        expect(page.locator(".structure-system-merge, .structure-chart-svg")).to_have_count(0)
        expect(page.locator("#page-root")).to_have_attribute(
            "data-structure-fetch-state", "reading"
        )
        expect(panel.locator(".chart-skeleton")).to_be_visible()
        page.wait_for_timeout(500)
        assert not state.get("hints"), "An existing receipt must not start a second job"
        assert state["polls"] >= 1
        state.update(
            finished=True,
            published=True,
            failed=outcome == "failed",
            same=outcome == "same_version",
        )
        expect(page.locator("#page-root")).to_have_attribute("data-structure-fetch-state", "idle")
        expect(panel.locator(".chart-skeleton")).to_have_count(0)
        if outcome == "new":
            expect(panel).to_have_attribute("data-snapshot-version", "published-new")
            expect(page.locator(".structure-system-merge")).to_have_count(3)
        else:
            expect(panel).to_have_attribute("data-snapshot-state", "unavailable")
            expect(page.locator(".structure-system-merge, .structure-chart-svg")).to_have_count(0)
        assert state.get("sync_refreshes", 0) == 0
        capture_workbench(page, "structure-stale-refresh-" + outcome)
        browser.close()


@pytest.mark.parametrize("changed_candle", [False, True])
def test_current_structure_is_painted_before_slow_higher_period(base_url, changed_candle):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"upper_pending": True}
        route_structure_job(page, state)
        held = []
        page.route(
            "**/precompute/tasks/structure-held-job?wait_ms=1000", lambda route: held.append(route)
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        assert page.goto(f"{base_url}/structure-page").status == 200
        expect(page.locator(".chart-skeleton")).to_be_visible()
        page.wait_for_timeout(500)
        assert len(held) == 1 and state["upper_route"]
        state["published"] = True
        held.pop().fulfill(json={"status": "completed"})
        panel = page.locator("#structure-chart-panel")
        expect(panel).to_have_attribute("data-snapshot-version", "published-new")
        expect(page.locator("#page-root")).to_have_attribute(
            "data-structure-fetch-state", "reading"
        )
        assert state["reads"] == 2
        chart = panel.locator(".structure-chart-svg")
        expect(chart).to_be_visible()
        control = panel.locator('[data-structure-price-mode="line"]')
        control.focus()
        chart.evaluate("svg => { window.firstStructureChart = svg; }")
        state["changed_candle"] = changed_candle
        state["upper_pending"] = False
        state["upper_route"].fulfill(json={"status": "completed"})
        expect(page.locator("#page-root")).to_have_attribute("data-structure-fetch-state", "idle")
        expect(panel).to_have_attribute("data-snapshot-version", "published-new")
        assert chart.evaluate("svg => svg === window.firstStructureChart") is not changed_candle
        if not changed_candle:
            page.evaluate("""async () => {
                window.dispatchEvent(new Event('resize'));
                await new Promise(requestAnimationFrame);
            }""")
            assert chart.evaluate("svg => svg === window.firstStructureChart")
            expect(control).to_be_focused()
            control.click()
            expect(panel.locator("[data-structure-close-line]")).to_be_visible()
        assert state["reads"] == 3 and not errors
        browser.close()
