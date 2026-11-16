"""Evidence renders while judgement is queued, running or failing."""

from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import analysis_payload, capture_errors
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL


def install_evidence(page, state):
    def route_api(route):
        url = route.request.url
        state.setdefault("requests", []).append(url)
        if "/analysis/bundle" in url:
            payload = analysis_payload(state.get("rsi", 62), status="missing")
            payload.update(
                data_origin="stored_candles",
                decision_state="pending",
                mode=None,
                refresh_task_key="evidence-job",
                final_decision={},
            )
            if state.get("empty"):
                payload.update(candles=[], data_origin="missing")
            if state.get("task") == "completed":
                payload.update(
                    status="ready", decision_state="ready", data_origin="snapshot", mode="range"
                )
            route.fulfill(json=payload)
        elif "/precompute/tasks/" in url:
            route.fulfill(
                json={"status": state.get("task", "running"), "last_error": "judgement failed"}
            )
        elif "/precompute/hint" in url:
            route.fulfill(json={"status": "queued", "queued_keys": ["evidence-job"]})
        elif "/marks/latest" in url:
            route.fulfill(
                json={
                    "mark_price": "2540.47",
                    "source": "live:test",
                    "ts_event": page.evaluate("new Date().toISOString()"),
                }
            )
        else:
            fixture_api(route)

    page.route("**/api/v1/**", route_api)


def test_data_renders_before_decision_and_survives_decision_failure():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        install_evidence(page, state)
        errors = capture_errors(page)
        page.goto(f"{BASE_URL}/indicators-page")
        expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)
        expect(page.locator("#analysis-mark-close")).to_have_text("341")
        expect(page.locator("#analysis-statusbar")).to_contain_text("交易判断更新中")
        expect(page.locator("#analysis-statusbar .status-banner")).to_have_count(1)
        expect(page.locator(".status-mode-badge")).to_have_count(0)
        expect(page.locator(".analysis-skeleton-card")).to_have_count(0)
        expect(page.locator(".analysis-is-transitioning")).to_have_count(0)
        assert page.locator("canvas").count() == 6
        state["task"] = "error"
        expect(page.locator(".analysis-recovery-note")).to_contain_text("保留最近有效")
        expect(page.locator("#analysis-mark-close")).to_have_text("341")
        expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)
        assert errors == []
        browser.close()


def test_new_evidence_appears_during_task_and_completed_decision_is_reread():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"empty": True}
        install_evidence(page, state)
        errors = capture_errors(page)
        page.goto(f"{BASE_URL}/indicators-page")
        expect(page.locator("#page-root")).to_have_attribute(
            "data-analysis-availability", "pending"
        )
        state["empty"] = False
        expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9, timeout=6000)
        expect(page.locator("#analysis-mark-close")).to_have_text("341")
        assert state.get("task", "running") == "running"
        state.update(task="completed", rsi=74)
        expect(page.locator('[data-workbench-id="analysis:rsi"] .signal-value')).to_contain_text(
            "74"
        )
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        expect(page.locator(".status-mode-badge")).not_to_have_text("交易判断更新中")
        assert errors == []
        browser.close()


def test_instrument_switch_and_spa_exit_cancel_progress_reads():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        state = {}
        install_evidence(page, state)
        errors = capture_errors(page)
        page.goto(f"{BASE_URL}/indicators-page")
        expect(page.locator("#analysis-signal-cards > .signal-card")).to_have_count(9)
        state["rsi"] = 78
        page.locator('.instrument-pill[data-instrument-id="eth-usdt-perp"]').click()
        expect(page.locator('[data-workbench-id="analysis:rsi"] .signal-value')).to_contain_text(
            "78"
        )
        if page.locator("#reference-tools-body").is_hidden():
            page.locator('[data-shell-action="toggle-tools"]').click()
        page.locator('.app-sidebar [data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-workspace")).to_be_visible()
        count = len(state["requests"])
        page.clock.fast_forward(5 * 60 * 1000)
        page.wait_for_timeout(50)
        assert len(state["requests"]) == count
        assert errors == []
        browser.close()


def test_missing_candles_and_failed_judgement_do_not_clear_live_price():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"empty": True, "task": "error"}
        install_evidence(page, state)
        page.goto(f"{BASE_URL}/indicators-page")
        expect(page.locator("#page-root")).to_have_attribute(
            "data-analysis-availability", "unavailable"
        )
        expect(page.locator("#analysis-mark-price")).to_have_text("2,540.47")
        expect(page.locator("#analysis-mark-freshness")).to_have_text("实时")
        expect(page.locator("#analysis-mark-close")).to_have_text("—")
        browser.close()
