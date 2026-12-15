"""Track a single cold publication without restarting the chart reads."""

from collections import Counter
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_workbench_browser_contract import BASE_URL
from test_workspace_chart_zoom_browser import (
    install_payloads,
    open_price_details,
    published_payloads,
)


@pytest.mark.parametrize(
    "outcome", ["success", "wrong_view", "wrong_snapshot", "failed", "switch", "resume"]
)
def test_cold_workspace_follows_only_the_selected_job(outcome):
    main, _, _, rows = published_payloads("traditional")
    identity = {
        "job_id": "cold-job",
        "view_key": "xaut-usdt|weekly|traditional_weekly",
        "dedupe_key": "weekly-key",
    }
    receipt = {
        **identity,
        "availability": "refreshing",
        "instrument_id": "xaut-usdt",
        "market": "traditional",
        "horizon": "weekly",
        "job_status": "queued",
        "job_phase": "queued",
    }
    reads = Counter()
    recovery = []
    errors = []

    def opportunity(route):
        url = urlsplit(route.request.url)
        if "horizon=daily" in url.query:
            # The new publication must identify its own view. Do not attach
            # the previous weekly series to a daily snapshot.
            daily_view = {**main["published_views"][0], "snapshot_id": "daily-snapshot"}
            route.fulfill(
                json={
                    **main,
                    "horizon": "daily",
                    "snapshot_id": daily_view["snapshot_id"],
                    "published_views": [daily_view],
                    "series": [],
                    "observations": [],
                }
            )
            return
        reads["main"] += 1
        if (
            outcome in {"failed", "wrong_view", "wrong_snapshot"}
            and "t" not in parse_qs(url.query)
            and reads["main"] > 1
        ):
            # Hold the automatic retry while checking that no rejected
            # publication is visible. Only a new good response may recover.
            recovery.append(route)
            return
        if "t" in parse_qs(url.query):
            route.fulfill(json=main)
        else:
            route.fulfill(json=receipt)

    def status(route):
        reads["job"] += 1
        if reads["job"] == 1:
            route.fulfill(
                json={**identity, "status": "running", "phase": "computing", "progress": 40}
            )
            return
        data = {**identity, "status": "success", "snapshot_id": main["snapshot_id"]}
        if outcome == "wrong_view":
            data["view_key"] = "xqqq-usdt|weekly|traditional_weekly"
        if outcome == "wrong_snapshot":
            data["snapshot_id"] = "foreign"
        if outcome == "failed":
            data.update(status="failed", error_code="external_reads_disabled")
        route.fulfill(json=data)

    def record(request):
        path = urlsplit(request.url).path
        if path.endswith(("/analysis/bundle", "/structure/tab/bundle", "/context", "/versions")):
            reads[path.split("/api/v1/")[-1]] += 1

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on("response", lambda r: errors.append(r.url) if r.status >= 400 else None)
        page.on("request", record)
        install_payloads(page, "traditional")
        page.route("**/trading-workspace/opportunities?**", opportunity)
        page.route("**/trading-workspace/opportunities/refresh/cold-job?wait_ms=*", status)
        url = f"{BASE_URL}/traditional?instrument=xaut-usdt&horizon=weekly"
        assert page.goto(url, wait_until="domcontentloaded").status == 200
        root = page.locator(".tws-root")
        expect(root.locator('[data-region="readings"]')).to_contain_text("40%")
        if outcome == "resume":

            def visibility(hidden):
                page.evaluate(
                    """hidden => {
                        Object.defineProperty(document, 'hidden', {
                            configurable: true, value: hidden,
                        });
                        document.dispatchEvent(new Event('visibilitychange'));
                    }""",
                    hidden,
                )

            visibility(True)
            page.wait_for_timeout(750)
            assert reads["job"] == 1
            visibility(False)
            expect(root).to_have_attribute("data-ws-phase", "ready")
            assert reads["job"] == 2
            assert reads["main"] == 3
        elif outcome == "switch":
            page.locator('[data-ws-horizon="daily"]').first.click()
            expect(root).to_have_attribute("data-ws-phase", "ready")
            # Advance past the scheduled check to prove it was cancelled.
            page.wait_for_timeout(650)
            assert reads["job"] == 1
            assert "horizon=daily" in page.url
        else:
            if outcome == "success":
                expect(root).to_have_attribute("data-ws-phase", "ready")
                open_price_details(page)
                expect(page.locator(".tws-chart-slot > .tws-caption")).to_contain_text(
                    rows[-1]["close"]
                )
                expect(page.locator("[data-ws-coverage]").first).to_contain_text("220 根周线")
            else:
                expect(root).to_have_attribute("data-ws-phase", "error")
                expect(root).to_contain_text("暂时没有可展示的行情，恢复后将自动显示。")
                expect(root).not_to_contain_text("外部" if outcome == "failed" else "不一致")
                expect(root).not_to_contain_text(rows[-1]["close"])
                expect(page.locator("[data-ws-chart-model]")).to_have_count(0)
            if outcome != "success":
                for _ in range(50):
                    if recovery:
                        break
                    page.wait_for_timeout(20)
                assert len(recovery) == 1
                assert reads["main"] == (3 if outcome == "wrong_snapshot" else 2)
                recovery[0].fulfill(json=main)
                expect(root).to_have_attribute("data-ws-phase", "ready")
                open_price_details(page)
                expect(page.locator(".tws-chart-slot > .tws-caption")).to_contain_text(
                    rows[-1]["close"]
                )
            else:
                assert reads["main"] == 2
            assert reads["job"] == 2
            # Polls reuse chart reads. Recovery starts one independent read.
            attempts = 1 if outcome == "success" else 2
            assert reads["trading-workspace/versions"] == attempts, reads
            assert reads["trading-workspace/context"] == attempts, reads
            assert reads["analysis/bundle"] == 2 * attempts, reads  # weekly plus daily SMA
            assert reads["structure/tab/bundle"] == attempts, reads
        assert not errors
        browser.close()
