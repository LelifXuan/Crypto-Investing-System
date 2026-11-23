"""Prices/LKG render while a tracked structure task is still held in progress."""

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
                payload["snapshot"]["snapshot_version"] = "published-new"
            elif state.get("stale"):
                payload.update(cache_state="stale", is_stale=True)
            else:
                payload.update(snapshot=None, cache_state="missing")
            if state.get("empty") and not state.get("prices_ready"):
                payload["candles"] = []
            if not state.get("published"):
                payload["refresh_task_key"] = "structure-held-job"
            route.fulfill(json=payload)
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
def test_structure_prices_render_before_slow_analysis_and_polling_settles(base_url, outcome):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        route_structure_job(page, state)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        response = page.goto(f"{base_url}/structure-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator(".structure-chart-svg")).to_be_visible(timeout=2000)
        expect(page.locator("#structure-chart-panel")).to_have_attribute(
            "data-snapshot-state", "price-only"
        )
        expect(page.locator("#structure-summary-panel")).to_contain_text("价格数据已就绪")
        expect(page.locator("#structure-summary-panel")).not_to_contain_text("结构分歧")
        assert state.get("sync_refreshes", 0) == 0
        page.wait_for_function(
            "document.querySelector('#structure-statusbar').textContent.includes('结构分析更新中')"
        )
        capture_workbench(page, f"structure-prices-first-{outcome}")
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
                expect(page.locator("#structure-statusbar")).to_contain_text(
                    "verification source unavailable" if outcome == "error" else "本轮未取得新结构"
                )
                expect(page.locator(".structure-chart-svg")).to_be_visible()
        polls = state["polls"]
        page.wait_for_timeout(1300)
        assert state["polls"] == polls, "Polling must stop on completion, failure or SPA exit"
        assert errors == []
        assert state.get("sync_refreshes", 0) == 0
        capture_workbench(page, f"structure-prices-first-{outcome}-settled")
        browser.close()


def test_structure_stale_and_manual_refresh_keep_lkg_visible(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"stale": True}
        route_structure_job(page, state)
        page.goto(f"{base_url}/structure-page", wait_until="domcontentloaded")
        expect(page.locator("#structure-chart-panel")).to_have_attribute(
            "data-snapshot-version", "fixture-v1", timeout=2000
        )
        expect(page.locator(".structure-system-merge")).to_have_count(3)
        # The stale read has already queued its deduplicated task.
        expect(page.locator("#structure-chart-panel")).to_have_attribute(
            "data-snapshot-version", "fixture-v1"
        )
        expect(page.locator("#page-root")).to_have_attribute(
            "data-structure-fetch-state", "reading"
        )
        page.wait_for_function(
            "document.querySelector('#structure-statusbar').textContent.includes('结构分析更新中')"
        )
        assert not state.get("hints"), "An existing receipt must not start a second job"
        assert state["polls"] >= 1
        state.update(finished=True, failed=True)
        expect(page.locator("#page-root")).to_have_attribute("data-structure-fetch-state", "idle")
        expect(page.locator("#structure-chart-panel")).to_have_attribute(
            "data-snapshot-version", "fixture-v1"
        )
        expect(page.locator(".structure-system-merge")).to_have_count(3)
        assert state.get("sync_refreshes", 0) == 0
        capture_workbench(page, "structure-stale-refresh-failure-keeps-lkg")
        browser.close()


def test_structure_new_prices_appear_before_task_publishes_structure(base_url):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"empty": True}
        route_structure_job(page, state)
        page.goto(f"{base_url}/structure-page", wait_until="domcontentloaded")
        expect(page.locator("#structure-chart-panel")).to_have_attribute(
            "data-snapshot-state", "missing"
        )
        state["prices_ready"] = True
        expect(page.locator(".structure-chart-svg")).to_be_visible(timeout=5000)
        expect(page.locator("#structure-chart-panel")).to_have_attribute(
            "data-snapshot-state", "price-only"
        )
        assert not state.get("published")
        capture_workbench(page, "structure-delayed-prices-before-analysis")
        browser.close()
