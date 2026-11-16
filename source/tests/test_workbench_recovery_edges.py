import json

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from retained_monitoring_component import install_retained_monitoring
from test_command_palette_browser_contract import fixture_api
from test_workbench_browser_contract import BASE_URL, _btc_payload, _json, _monitoring_payload


@pytest.mark.parametrize("outcome", ["success", "failed", "leave"])
def test_cold_url_waits_for_job_and_cannot_update_after_navigation(outcome):
    ready = False
    job_requests = []

    def route_api(route):
        url = route.request.url
        if "/btc-derivatives/dashboard/refresh" in url:
            _json(route, {"job_id": "fixture-job", "status": "queued", "poll_after_ms": 250})
        elif "/btc-derivatives/dashboard" in url:
            _json(route, _btc_payload() if ready else {"snapshot_state": "data_insufficient"})
        elif "fixture-job" in url:
            job_requests.append(route)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_monitoring(page)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/btc-derivatives-page?inspect=btc:metric:funding")
        for _ in range(40):
            if job_requests:
                break
            page.wait_for_timeout(50)
        assert job_requests
        assert "inspect=" not in page.url
        assert page.locator("#btc-workbench-inspector").count() == 0
        if outcome == "leave":
            if page.locator("#reference-tools-body").is_hidden():
                page.locator('[data-shell-action="toggle-tools"]').click()
            page.locator('[data-page-link="knowledge-base"]').click()
            page.locator(".knowledge-hero").wait_for()
            _json(job_requests.pop(), {"status": "success"})
            page.wait_for_timeout(400)
            assert page.locator(".knowledge-hero").is_visible()
            assert page.locator(".workbench-inspector").count() == 0
            assert "inspect=" not in page.url
        else:
            ready = outcome == "success"
            _json(job_requests.pop(), {"status": outcome})
            if ready:
                page.locator(".btc-direction-overview").wait_for()
                assert page.locator("#btc-workbench-inspector").count() == 0
                assert "inspect=" not in page.url
            else:
                page.locator(
                    ".btc-warming-state, .workbench-recovery-note, .btc-derivatives-page"
                ).first.wait_for()
                assert "inspect=" not in page.url
        assert not errors
        browser.close()


@pytest.mark.parametrize("trust_version", ["macro-trust-v1", "v1"])
def test_monitoring_lkg_restores_while_network_is_pending_then_fails(trust_version):
    pending = []
    failed = False

    def route_api(route):
        if "/monitoring/dashboard" in route.request.url:
            if failed:
                route.abort("failed")
            else:
                pending.append(route)
        elif "/monitoring/macro-overview" in route.request.url:
            _json(route, {})
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_monitoring(page)
        saved = json.dumps(
            {"instrumentId": "btc-usdt-perp", "timeframe": "1d", "bundle": _monitoring_payload()}
        )
        page.add_init_script(
            f"sessionStorage.setItem('monitoring.dashboard.lastSnapshot.{trust_version}', "
            + json.dumps(saved)
            + ");"
        )
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/monitoring-page?inspect=monitoring:macro")
        if trust_version == "macro-trust-v1":
            page.locator(".macro-score-block > strong").wait_for()
            assert page.locator(".macro-score-block > strong").inner_text() == "62"
        else:
            # Pre-upgrade snapshots may contain placeholder macro values.
            # Preserve them in storage for audit, but never restore them as LKG.
            page.locator(".monitoring-cold-spinner").first.wait_for()
            assert page.locator(".macro-score-block > strong").count() == 0
        for _ in range(40):
            if pending:
                break
            page.wait_for_timeout(50)
        assert pending
        failed = True
        pending.pop().abort("failed")
        if trust_version == "macro-trust-v1":
            page.get_by_text("监控快照读取失败，已保留上一份可用快照。").wait_for()
            assert page.locator(".macro-score-block > strong").inner_text() == "62"
        else:
            page.get_by_text("监控快照暂不可用；可刷新或稍后自动更新。").first.wait_for()
            assert page.locator(".macro-score-block > strong").count() == 0
        assert page.locator("#monitoring-inspector").count() == 0
        assert "inspect=" not in page.url
        browser.close()


def test_chart_selection_refresh_resize_and_context_reset():
    reads = 0

    def route_api(route):
        nonlocal reads
        if "/btc-derivatives/dashboard/refresh" in route.request.url:
            _json(route, {"status": "success"})
        elif "/btc-derivatives/dashboard" in route.request.url:
            reads += 1
            _json(route, _btc_payload(funding=0.01 * reads))
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_monitoring(page)
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/btc-derivatives-page")
        canvas = page.locator('[data-chart-id="leverage_pressure_timeline"] canvas').first
        canvas.wait_for()
        page.wait_for_function("Object.keys(Chart.instances).length > 0")
        canvas.click()
        assert page.locator(".workbench-inspector").count() == 0
        wake_reader(page)
        page.wait_for_function("""() => {
          const el=document.querySelector('[data-chart-id="leverage_pressure_timeline"] canvas');
          return Chart.getChart(el)?.data.datasets.some(
            d=>d.label==='Funding Z' && d.data.includes(0.02));
        }""")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.wait_for_function("""() => {
          const el=document.querySelector('[data-chart-id="leverage_pressure_timeline"] canvas');
          return Chart.getChart(el)?.width === el.clientWidth;
        }""")
        # This fixture has three points over two days; it cannot offer 30D.
        expect(page.locator('[data-dropdown-id="btc-window"]')).to_have_count(0)
        page.wait_for_function("!new URL(location.href).searchParams.has('inspect')")
        assert page.locator("#btc-workbench-inspector").count() == 0
        browser.close()


def test_btc_failed_refresh_retains_committed_lkg_without_sidebar():
    published = {**_btc_payload(), "generated_at": "2026-10-28T02:00:00Z"}

    def route_api(route):
        if "/btc-derivatives/dashboard" in route.request.url and state["failed"]:
            route.fulfill(status=503, json={"detail": "verification unavailable"})
        elif "/btc-derivatives/dashboard" in route.request.url:
            _json(route, published)
        else:
            fixture_api(route)

    state = {"failed": False}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_retained_monitoring(page)
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/btc-derivatives-page?inspect=btc:metric:funding")
        chart = page.locator('[data-chart-id="leverage_pressure_timeline"] canvas').first
        chart.wait_for()
        before = chart.evaluate("el=>Chart.getChart(el).data.datasets.map(d=>d.data)")
        state["failed"] = True
        wake_reader(page)
        page.locator(".btc-operation-status").wait_for()
        assert chart.evaluate("el=>Chart.getChart(el).data.datasets.map(d=>d.data)") == before
        assert page.locator("#btc-workbench-inspector").count() == 0
        assert "inspect=" not in page.url
        state["failed"] = False
        wake_reader(page)
        expect(page.locator(".btc-operation-status")).to_have_count(0)
        assert chart.evaluate("el=>Chart.getChart(el).data.datasets.map(d=>d.data)") == before
        browser.close()
