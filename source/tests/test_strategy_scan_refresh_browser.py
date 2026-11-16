"""Partial scans converge without another click; leaving cancels the poll."""

from datetime import UTC, datetime

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_strategy_scan_refresh import partial_scan
from test_workbench_browser_contract import BASE_URL, capture_workbench


def test_stale_published_direction_is_visible_but_never_promoted():
    payload = partial_scan()
    payload.update(
        scanned_at=datetime.now(UTC).isoformat(), timeframes=["1w", "1d", "4h"], ranked=[]
    )
    for cell in payload["matrix"]:
        cell.update(cache_state="stale", direction="WAIT", qualified=False)
    payload["matrix"][0].update(direction="LONG", direction_label="做多")
    payload["matrix"][1].update(direction="SHORT", direction_label="做空")
    payload["cache_meta"].update(
        source="stale_revalidating",
        message="后台正在更新扫描；当前展示上次发布的结果。",
        refresh_job={"job_id": "stale-proof", "status": "running"},
    )
    ready = False

    def route_api(route):
        url = route.request.url
        if "/refresh-jobs/stale-proof" in url:
            route.fulfill(
                json={"job_id": "stale-proof", "status": "success" if ready else "running"}
            )
        elif "/strategy/scan" in url:
            if ready:
                for cell in payload["matrix"]:
                    cell.update(cache_state="fresh", direction="WAIT", qualified=False)
                payload["cache_meta"].pop("refresh_job", None)
            route.fulfill(json=payload)
        else:
            fixture_api(route)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/v1/**", route_api)
            page.goto(f"{BASE_URL}/strategy-page")
            stale = page.locator(".scan-cell-stale")
            expect(stale).to_have_count(15)
            expect(stale.nth(0).locator("strong")).to_have_text("上次：做多")
            expect(stale.nth(1).locator("strong")).to_have_text("上次：做空")
            expect(stale.nth(0).locator("small")).to_have_text("数据更新中")
            expect(stale.nth(0)).to_have_attribute("data-tone", "neutral")
            expect(stale.nth(0).locator("button")).to_be_disabled()
            assert stale.nth(0).locator("svg").count() == 0
            assert page.locator("#strategy-scan-ranked .scan-ranked-card").count() == 0
            capture_workbench(page, "strategy-stale-published-direction")
            ready = True
            wake_reader(page)
            expect(page.locator(".scan-cell-stale")).to_have_count(0, timeout=10000)
            expect(page.locator(".scan-cell-wait")).to_have_count(15)
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize("height", [1440, 1600])
@pytest.mark.parametrize("terminal", ["success", "failed"])
def test_partial_scan_tracks_job_then_renders_terminal_result(height, terminal):
    payload = partial_scan()
    payload.update(
        scanned_at=datetime.now(UTC).isoformat(), timeframes=["1w", "1d", "4h"], ranked=[]
    )
    for cell in payload["matrix"]:
        cell.update(direction="WAIT", qualified=False, qualification_reasons=["NO_DIRECTION"])
    receipt = {"job_id": "scan-proof", "status": "running", "phase": "building_eth"}
    calls = {"job": 0, "force": 0}

    def route_api(route):
        url = route.request.url
        if "/refresh-jobs/scan-proof" in url:
            calls["job"] += 1
            receipt["status"] = terminal
            route.fulfill(json=receipt)
        elif "/strategy/scan" in url:
            if "force=true" in url:
                calls["force"] += 1
            if receipt["status"] == "success":
                for cell in payload["matrix"]:
                    cell["cache_state"] = "fresh"
            payload["cache_meta"]["refresh_job"] = dict(receipt)
            route.fulfill(json=payload)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": height})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/strategy-page")
        expect(page.locator(".scan-cell-pending")).to_have_count(12)
        if terminal == "success":
            expect(page.locator(".scan-cell-pending")).to_have_count(0, timeout=10000)
            expect(page.locator(".scan-cell-wait")).to_have_count(15)
        else:
            expect(page.locator(".scan-cell-pending small")).to_have_text(
                ["更新失败"] * 12, timeout=10000
            )
            expect(page.locator("#strategy-scan-ranked")).not_to_contain_text("数据准备中")
        assert calls["job"] >= 1
        navigate_with_sidebar(page, "监控总览")
        page.wait_for_url("**/monitoring-page")
        before = calls["job"]
        page.wait_for_timeout(1800)
        assert calls["job"] == before
        assert not errors
        browser.close()


def test_failed_btc_cells_recover_after_one_refresh_without_changing_other_assets():
    payload = partial_scan()
    payload.update(
        scanned_at=datetime.now(UTC).isoformat(), timeframes=["1w", "1d", "4h"], ranked=[]
    )
    for cell in payload["matrix"]:
        cell.update(
            cache_state="missing" if cell["instrument_id"] == "btc-usdt-perp" else "fresh",
            direction="WAIT",
            qualified=False,
            qualification_reasons=["NO_DIRECTION"],
        )
    receipt = {"job_id": "btc-recovery", "status": "failed"}
    calls = {"refresh": 0, "poll": 0}

    def route_api(route):
        url = route.request.url
        if "/refresh-jobs/btc-recovery" in url:
            calls["poll"] += 1
            receipt["status"] = "success"
            route.fulfill(json=receipt)
        elif "/strategy/scan" in url:
            if "force=true" in url:
                calls["refresh"] += 1
                receipt.update(status="running", phase="building_btc")
            if receipt["status"] == "success":
                for cell in payload["matrix"]:
                    cell["cache_state"] = "fresh"
                payload["cache_meta"].pop("refresh_job", None)
            else:
                payload["cache_meta"]["refresh_job"] = dict(receipt)
            route.fulfill(json=payload)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/strategy-page")
        expect(page.locator(".scan-cell-pending small")).to_have_text(["更新失败"] * 3)
        expect(page.locator(".scan-cell-wait")).to_have_count(12)
        receipt.update(status="running", phase="building_btc")
        wake_reader(page)
        expect(page.locator(".scan-cell-pending")).to_have_count(0, timeout=10000)
        expect(page.locator(".scan-cell-wait")).to_have_count(15)
        expect(page.locator("#strategy-scan-matrix")).not_to_contain_text("更新失败")
        page.get_by_role("button", name="机会列表", exact=True).click()
        expect(page.locator("#strategy-scan-ranked")).not_to_contain_text("更新失败")
        page.get_by_role("button", name="机会矩阵", exact=True).click()
        capture_workbench(page, "strategy-btc-recovered-after-targeted-refresh")
        assert calls == {"refresh": 0, "poll": 1}
        assert not errors
        browser.close()


@pytest.mark.parametrize("job_failure", ["stalled", "unavailable"])
def test_published_scan_updates_while_job_status_cannot_be_read(job_failure):
    payload = partial_scan()
    payload.update(
        scanned_at=datetime.now(UTC).isoformat(), timeframes=["1w", "1d", "4h"], ranked=[]
    )
    for cell in payload["matrix"]:
        cell.update(direction="WAIT", qualified=False, qualification_reasons=["NO_DIRECTION"])
    payload["cache_meta"]["refresh_job"] = {
        "job_id": "blocked-status",
        "status": "running",
        "phase": "building_eth",
    }
    reads = {"scan": 0, "job": 0}

    def route_api(route):
        url = route.request.url
        if "/refresh-jobs/blocked-status" in url:
            reads["job"] += 1
            route.fulfill(status=503, json={"detail": "fixture unavailable"})
        elif "/strategy/scan" in url:
            reads["scan"] += 1
            if reads["scan"] > 1:
                for cell in payload["matrix"]:
                    if cell["instrument_id"] == "eth-usdt-perp":
                        cell["cache_state"] = "fresh"
                payload["cache_meta"]["refresh_job"]["phase"] = "building_hype"
            route.fulfill(json=payload)
        else:
            fixture_api(route)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        if job_failure == "stalled":
            # Hold the status request until the page aborts it; scan reads
            # must still render the publication while that request is pending.
            page.add_init_script("""(() => {
              window.pendingJobStarted = 0;
              window.pendingJobAborted = 0;
              const original = window.fetch.bind(window);
              window.fetch = (input, options = {}) => {
                const url = typeof input === 'string' ? input : input.url;
                if (!url.includes('/refresh-jobs/blocked-status')) return original(input, options);
                window.pendingJobStarted += 1;
                return new Promise((resolve, reject) => {
                  const cancel = () => {
                    window.pendingJobAborted += 1;
                    reject(options.signal.reason);
                  };
                  if (options.signal.aborted) cancel();
                  else options.signal.addEventListener('abort', cancel, {once: true});
                });
              };
            })();""")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/strategy-page")
        expect(page.locator(".scan-cell-pending")).to_have_count(12)
        expect(page.locator(".scan-cell-pending")).to_have_count(9, timeout=5000)
        assert reads["scan"] >= 2
        if job_failure == "stalled":
            assert page.evaluate("window.pendingJobStarted") == 1
            assert page.evaluate("window.pendingJobAborted") == 0
        else:
            assert reads["job"] >= 1
        capture_workbench(page, f"strategy-partial-publication-{job_failure}")
        navigate_with_sidebar(page, "监控总览")
        page.wait_for_url("**/monitoring-page")
        if job_failure == "stalled":
            page.wait_for_function("window.pendingJobAborted === 1")
        before = reads["scan"]
        page.wait_for_timeout(1800)
        assert reads["scan"] == before
        assert not errors
        browser.close()
