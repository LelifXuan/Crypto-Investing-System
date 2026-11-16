"""Browser plugin absent: deterministic outages, recovery and real chart objects."""

import os
import re
from pathlib import Path

from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, _btc_payload
from verify_pages import verify_btc_derivatives_data

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.live_service import _empty_dashboard


def unavailable():
    return _empty_dashboard(
        LiveSnapshotEnvelope(snapshot_state="data_insufficient"),
        expiry_mode="fixed",
        maturity_bucket="60D",
        window=None,
        strike_range_pct="30",
    ).model_dump(mode="json")


def install(page, state):
    def respond(route):
        url = route.request.url
        if "/btc-derivatives/dashboard/refresh" in url:
            state["posts"] = state.get("posts", 0) + 1
            if state.get("hold_refresh"):
                state.setdefault("held", []).append(route)
                return
            route.fulfill(
                json={"status": "success"}
                if state.get("refresh_success")
                else {"job_id": "recovery-fixture", "status": "queued"}
            )
        elif "/refresh-jobs/recovery-fixture" in url:
            route.fulfill(
                json={
                    "job_id": "recovery-fixture",
                    "status": "failed",
                    "error": "temporary_public_source_failure",
                }
            )
        elif "/btc-derivatives/dashboard" in url:
            state["reads"] = state.get("reads", 0) + 1
            route.fulfill(json=_btc_payload() if state.get("available") else unavailable())
        else:
            fixture_api(route)

    page.route("**/api/v1/**", respond)


def capture(page, name):
    folder = Path(os.environ.get("VERIFY_SCREENSHOT_DIR", "tests/screenshots"))
    folder.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(folder / f"btc-recovery-{name}.png"), full_page=True)


def test_empty_http_200_fails_gate_then_recovers_without_another_live_post():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        state, errors = {}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install(page, state)
        page.goto(f"{BASE_URL}/btc-derivatives-page", wait_until="domcontentloaded")
        page.clock.run_for(1100)
        expect(page.locator(".btc-chart-card.is-empty").first).to_be_visible()
        expect(page.locator("#page-root")).to_have_attribute("data-btc-fetch-state", "idle")
        assert verify_btc_derivatives_data(page, timeout_ms=250)[0] is False
        before = state["reads"]
        with page.expect_response(lambda r: "/btc-derivatives/dashboard" in r.url):
            page.clock.run_for(6000)
        assert state["reads"] > before
        before = state["reads"]
        state["available"] = True
        page.clock.run_for(11000)
        expect(page.locator('[data-chart-id="leverage_pressure_timeline"] canvas')).to_be_visible()
        assert state["reads"] > before and state["posts"] == 1
        assert verify_btc_derivatives_data(page)[0] is True
        capture(page, "automatic-read-recovered")
        assert not errors, errors
        browser.close()


def test_empty_update_preserves_same_filter_last_known_good():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state, errors = {"available": True, "refresh_success": True}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install(page, state)
        page.goto(f"{BASE_URL}/btc-derivatives-page", wait_until="domcontentloaded")
        canvas = page.locator('[data-chart-id="leverage_pressure_timeline"] canvas')
        expect(canvas).to_be_visible()
        chart_values = (
            "el=>window.Chart.getChart(el).data.datasets.map(({label,data})=>({label,data}))"
        )
        original = canvas.evaluate(chart_values)
        state["available"] = False
        wake_reader(page)
        expect(page.locator("#page-root")).to_contain_text("保留上次衍生品快照")
        expect(canvas).to_be_visible()
        assert canvas.evaluate(chart_values) == original
        assert state.get("posts", 0) == 0
        capture(page, "last-known-good")
        assert not errors, errors
        browser.close()


def test_spa_exit_stops_empty_recovery_timer():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        state, errors = {}, []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install(page, state)
        page.goto(f"{BASE_URL}/btc-derivatives-page", wait_until="domcontentloaded")
        page.clock.run_for(1100)
        expect(page.locator(".btc-chart-card.is-empty").first).to_be_visible()
        before = state["reads"]
        if page.locator("#reference-tools-body").is_hidden():
            page.get_by_role("button", name="展开配置与参考", exact=True).click()
        page.locator('.app-sidebar [data-page-link="knowledge-base"]').click()
        expect(page.locator(".knowledge-hero")).to_be_visible()
        page.clock.run_for(120000)
        assert state["reads"] == before and state["posts"] == 1
        assert not errors, errors
        browser.close()


def test_background_empty_reads_keep_chart_without_restarting_source_refresh():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        state = {"available": True, "hold_refresh": True}
        install(page, state)
        page.goto(f"{BASE_URL}/btc-derivatives-page", wait_until="domcontentloaded")
        canvas = page.locator('[data-chart-id="leverage_pressure_timeline"] canvas')
        expect(canvas).to_be_visible()
        state["available"] = False
        original = canvas.evaluate(
            "el=>window.Chart.getChart(el).data.datasets.map(({label,data})=>({label,data}))"
        )
        wake_reader(page)
        expect(page.locator("#page-root")).to_contain_text("保留上次衍生品快照")
        page.clock.run_for(1_801_000)
        page.wait_for_timeout(100)
        assert state.get("posts", 0) == 0 and not state.get("held")
        assert 2 <= state["reads"] <= 40, "Thirty minutes must not create a request storm"
        expect(canvas).to_be_visible()
        assert (
            canvas.evaluate(
                "el=>window.Chart.getChart(el).data.datasets.map(({label,data})=>({label,data}))"
            )
            == original
        )
        # Accelerating a 30-minute virtual clock can make an intercepted read
        # time out; both the empty-response and timeout notice preserve LKG.
        expect(page.locator("#page-root")).to_contain_text(re.compile("保留.*衍生品快照"))
        browser.close()
