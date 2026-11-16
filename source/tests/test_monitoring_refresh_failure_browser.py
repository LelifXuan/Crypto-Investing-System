"""The retained monitoring view reports failed refreshes and keeps its snapshot."""

import json

from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import _monitoring_payload


def test_manual_refresh_cancels_older_macro_enhancement(base_url):
    old = _monitoring_payload(score=62)
    current = _monitoring_payload(score=71)
    state = {"current": False}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_retained_monitoring(page)
            page.add_init_script(
                """(() => {
                  const original = window.fetch.bind(window);
                  window.oldMacroRequest = null;
                  window.fetch = (input, init = {}) => {
                    const url = String(input?.url || input);
                    if (url.includes('/monitoring/macro-overview') && !window.oldMacroRequest) {
                      return new Promise(resolve => {
                        window.oldMacroRequest = {
                          signal: init.signal,
                          finish: () => resolve(new Response(JSON.stringify(OLD_MACRO),
                            {headers: {'Content-Type': 'application/json'}})),
                        };
                      });
                    }
                    return original(input, init);
                  };
                })();""".replace("OLD_MACRO", json.dumps(old["macro_overview"]))
            )

            def respond(route):
                url = route.request.url
                payload = current if state["current"] else old
                if "/monitoring/dashboard/refresh" in url or "/macro/sync" in url:
                    route.fulfill(json={"status": "success"})
                elif "/monitoring/dashboard" in url:
                    route.fulfill(json=payload)
                elif "/monitoring/macro-overview" in url:
                    route.fulfill(json=payload["macro_overview"])
                else:
                    fixture_api(route)

            page.route("**/api/v1/**", respond)
            page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
            page.wait_for_function("window.oldMacroRequest !== null")
            score = page.locator(".macro-score-block > strong")
            expect(score).to_have_text("62")
            state["current"] = True
            page.locator(".monitoring-refresh").click()
            expect(score).to_have_text("71")
            aborted = page.evaluate("window.oldMacroRequest.signal.aborted")
            page.evaluate("window.oldMacroRequest.finish()")
            page.wait_for_timeout(300)
            expect(score).to_have_text("71")
            assert aborted
        finally:
            browser.close()


def test_leaving_during_manual_refresh_cancels_it(base_url):
    payload = _monitoring_payload()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_retained_monitoring(page)
            page.add_init_script(
                """(() => {
                  const original = window.fetch.bind(window);
                  window.pendingManualMacro = null;
                  window.fetch = (input, init = {}) => {
                    const url = String(input?.url || input);
                    if (url.includes('/macro/sync')) {
                      return new Promise(resolve => {
                        window.pendingManualMacro = {
                          signal: init.signal,
                          finish: () => resolve(new Response('{}',
                            {headers: {'Content-Type': 'application/json'}})),
                        };
                      });
                    }
                    return original(input, init);
                  };
                })();"""
            )

            def respond(route):
                url = route.request.url
                if "/monitoring/dashboard" in url:
                    route.fulfill(json=payload)
                elif "/monitoring/macro-overview" in url:
                    route.fulfill(json=payload["macro_overview"])
                else:
                    fixture_api(route)

            page.route("**/api/v1/**", respond)
            page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
            expect(page.locator(".macro-score-block > strong")).to_have_text("62")
            page.locator(".monitoring-refresh").click()
            page.wait_for_function("window.pendingManualMacro !== null")
            page.locator('[data-shell-action="toggle-tools"]').click()
            page.locator('[data-page-link="knowledge-base"]').click()
            expect(page.locator(".knowledge-sections")).to_be_visible(timeout=10000)
            assert page.evaluate("window.pendingManualMacro.signal.aborted")
            page.evaluate("window.pendingManualMacro.finish()")
            page.wait_for_timeout(300)
            expect(page.locator(".knowledge-sections")).to_be_visible()
            expect(page.locator(".monitoring-detail-panel")).to_have_count(0)
        finally:
            browser.close()


def test_failed_refresh_keeps_published_values_and_explains_failure(base_url, tmp_path):
    payload = _monitoring_payload()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_retained_monitoring(page)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def respond(route):
                url = route.request.url
                if "/monitoring/dashboard/refresh" in url or "/macro/sync" in url:
                    route.fulfill(status=503, json={"detail": "refresh unavailable"})
                elif "/monitoring/dashboard" in url:
                    route.fulfill(json=payload)
                elif "/monitoring/macro-overview" in url:
                    route.fulfill(json=payload["macro_overview"])
                else:
                    fixture_api(route)

            page.route("**/api/v1/**", respond)
            response = page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
            assert response.status == 200
            score = page.locator(".macro-score-block > strong")
            expect(score).to_have_text("62")
            page.locator(".monitoring-refresh").click()
            expect(
                page.get_by_text("部分数据刷新未完成，当前显示可用快照。", exact=True)
            ).to_be_visible()
            expect(score).to_have_text("62")
            assert not errors
            guide = page.locator(".page-guide-fab")
            if guide.count() and guide.is_visible():
                guide.click()
            page.screenshot(path=str(tmp_path / "monitoring-refresh-failure.png"), full_page=True)
        finally:
            browser.close()


def test_empty_refresh_does_not_replace_a_published_monitoring_snapshot(base_url, tmp_path):
    payload = _monitoring_payload()
    state = {"empty": False}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_retained_monitoring(page)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def respond(route):
                url = route.request.url
                if "/monitoring/dashboard/refresh" in url or "/macro/sync" in url:
                    route.fulfill(json={"status": "success"})
                elif "/monitoring/dashboard" in url:
                    result = (
                        {"status": "missing", "cache_state": "missing", "macro_overview": None}
                        if state["empty"]
                        else payload
                    )
                    route.fulfill(json=result)
                elif "/monitoring/macro-overview" in url:
                    route.fulfill(json={} if state["empty"] else payload["macro_overview"])
                else:
                    fixture_api(route)

            page.route("**/api/v1/**", respond)
            page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
            score = page.locator(".macro-score-block > strong")
            expect(score).to_have_text("62")
            state["empty"] = True
            page.locator(".monitoring-refresh").click()
            expect(page.get_by_text("新快照尚未就绪，显示上次数据。", exact=True)).to_be_visible()
            expect(score).to_have_text("62")
            assert not errors
            page.screenshot(path=str(tmp_path / "monitoring-empty-refresh.png"), full_page=True)
            state["empty"] = False
            payload = _monitoring_payload(score=71)
            expect(page.locator(".monitoring-refresh")).to_be_enabled()
            page.locator(".monitoring-refresh").click()
            expect(score).to_have_text("71")
            expect(page.get_by_text("新快照尚未就绪，显示上次数据。", exact=True)).to_have_count(0)
        finally:
            browser.close()


def test_cold_empty_monitoring_does_not_claim_a_previous_snapshot(base_url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_retained_monitoring(page)

            def respond(route):
                url = route.request.url
                if "/monitoring/dashboard" in url:
                    route.fulfill(json={"status": "missing", "cache_state": "missing"})
                elif "/monitoring/macro-overview" in url:
                    route.fulfill(json={})
                else:
                    fixture_api(route)

            page.route("**/api/v1/**", respond)
            page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
            expect(page.get_by_text("宏观快照暂不可用", exact=True)).to_be_visible()
            expect(page.get_by_text("新快照尚未就绪，显示上次数据。", exact=True)).to_have_count(0)
        finally:
            browser.close()


def test_empty_macro_enhancement_cannot_erase_dashboard_macro(base_url):
    payload = _monitoring_payload()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_retained_monitoring(page)

            def respond(route):
                url = route.request.url
                if "/monitoring/dashboard" in url:
                    route.fulfill(json=payload)
                elif "/monitoring/macro-overview" in url:
                    route.fulfill(json={})
                else:
                    fixture_api(route)

            page.route("**/api/v1/**", respond)
            page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
            expect(page.get_by_text("新快照尚未就绪，显示上次数据。", exact=True)).to_be_visible()
            expect(page.locator(".macro-score-block > strong")).to_have_text("62")
        finally:
            browser.close()


def test_new_event_only_snapshot_is_not_replaced_by_old_macro(base_url):
    payload = _monitoring_payload()
    state = {"event_only": False}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            install_retained_monitoring(page)

            def respond(route):
                url = route.request.url
                if "/monitoring/dashboard/refresh" in url or "/macro/sync" in url:
                    route.fulfill(json={"status": "success"})
                elif "/monitoring/dashboard" in url:
                    route.fulfill(
                        json={
                            "status": "ready",
                            "cache_state": "fresh",
                            "alert_events": [{"alert_event_id": "new", "title": "New event"}],
                        }
                        if state["event_only"]
                        else payload
                    )
                elif "/monitoring/macro-overview" in url:
                    route.fulfill(json={} if state["event_only"] else payload["macro_overview"])
                else:
                    fixture_api(route)

            page.route("**/api/v1/**", respond)
            page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
            expect(page.locator(".macro-score-block > strong")).to_have_text("62")
            state["event_only"] = True
            page.locator(".monitoring-refresh").click()
            expect(page.get_by_text("宏观快照暂不可用", exact=True)).to_be_visible()
            expect(page.get_by_text("新快照尚未就绪，显示上次数据。", exact=True)).to_have_count(0)
            assert (
                page.evaluate(
                    """() => JSON.parse(sessionStorage.getItem(
                  'monitoring.dashboard.lastSnapshot.macro-trust-v1')).bundle.alert_events[0].alert_event_id"""
                )
                == "new"
            )
        finally:
            browser.close()
