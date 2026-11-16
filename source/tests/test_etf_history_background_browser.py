"""Exercise ETF background refresh and SPA cancellation in a real browser."""

from copy import deepcopy
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_reference_density_browser import density_payload
from test_workbench_browser_contract import BASE_URL, capture_workbench


def _install_history_fixture(page, state, *, terminal="success", interval=250):
    def respond(route):
        path = urlsplit(route.request.url).path
        if path == "/api/v1/ashare-etf/simulation":
            state["simulations"] += 1
            payload = deepcopy(density_payload(path))
            first = state["simulations"] == 1
            payload["meta"].update(
                data_source="eastmoney_kline",
                price_basis="unadjusted",
                source_status="stale" if first else "ok",
                history_snapshot_id=(
                    "etf-history:old"
                    if first
                    else "etf-history:middle"
                    if terminal == "wider" and state["simulations"] == 2
                    else "etf-history:new"
                ),
                history_sources={
                    "561560": {
                        "latest_source": "eastmoney_kline",
                        "price_adjustments": ["unadjusted"],
                        "unattributed_bars": 0,
                    }
                },
            )
            if first or terminal in {"failed", "mixed"}:
                payload["meta"]["history_refresh_job"] = {
                    "job_id": "etf-job",
                    "status": "queued" if first else "failed",
                    "progress": 0,
                    "poll_after_ms": interval,
                }
            if not first:
                payload["summary"]["final_total_value"] = (
                    "15500" if terminal == "wider" and state["simulations"] == 3 else "14500"
                )
                if terminal == "mixed":
                    payload["meta"]["price_basis"] = "mixed"
                    payload["meta"]["source_status"] = "unavailable"
                    payload["summary"]["months_simulated"] = 0
                    payload["summary"]["final_total_value"] = "0"
                    payload["summary"]["final_cost_value"] = "0"
                    payload["series"] = []
            if terminal == "wider" and state["simulations"] == 2:
                payload["meta"]["history_refresh_job"] = {
                    "job_id": "etf-job2",
                    "status": "queued",
                    "progress": 0,
                    "poll_after_ms": interval,
                }
            route.fulfill(json=payload)
        elif path in {"/api/v1/refresh-jobs/etf-job", "/api/v1/refresh-jobs/etf-job2"}:
            state["polls"] += 1
            status = (
                "running"
                if state["polls"] == 1 and terminal == "success"
                else "success"
                if terminal == "wider"
                else "failed"
                if terminal == "mixed"
                else terminal
            )
            route.fulfill(
                json={
                    "job_id": "etf-job",
                    "status": status,
                    "progress": 50,
                    "poll_after_ms": interval,
                    "error": "561560:replacement_incomplete" if status == "failed" else None,
                }
            )
        else:
            payload = density_payload(path)
            if payload is None:
                fixture_api(route)
            else:
                route.fulfill(json=payload)

    page.route("**/api/v1/**", respond)


def test_stale_curve_stays_visible_until_changed_history_is_read():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        errors, state = [], {"simulations": 0, "polls": 0}
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_history_fixture(page, state, interval=600)
        assert page.goto(BASE_URL + "/ashare-etf-page").status == 200
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        expect(page.locator("#etf-equity-status")).to_contain_text("历史数据更新中")
        expect(page.locator(".etf-equity-stats")).to_contain_text("12,400")
        page.locator("#etf-equity-initial-capital").evaluate("el => el.value = '12345'")
        expect(page.locator(".etf-equity-stats")).to_contain_text("14,500", timeout=15000)
        expect(page.locator("#etf-equity-initial-capital")).to_have_value("12345")
        expect(page.locator(".etf-equity-caption")).to_contain_text("东方财富")
        expect(page.locator(".etf-equity-caption")).to_contain_text("未复权价格")
        assert "561560" in page.locator(".etf-equity-caption span[title]").get_attribute("title")
        assert state == {"simulations": 2, "polls": 2}
        page.locator(".etf-data-details > summary").click()
        expect(page.locator("#etf-governance")).to_be_visible()
        capture_workbench(page, "etf-history-background-success")
        assert errors == []
        browser.close()


def test_failed_refresh_reads_partial_data_once_and_reports_coverage_conflict():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors, state = [], {"simulations": 0, "polls": 0}
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_history_fixture(page, state, terminal="failed")
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-status")).to_contain_text("无法覆盖旧数据", timeout=15000)
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        page.wait_for_timeout(750)
        assert state == {"simulations": 2, "polls": 1}
        assert errors == []
        browser.close()


def test_missing_one_symbol_keeps_the_other_series_visible():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})

        def respond(route):
            path = urlsplit(route.request.url).path
            payload = density_payload(path)
            if path == "/api/v1/ashare-etf/simulation":
                payload["meta"].update(
                    source_status="partial",
                    symbols_with_data=["561560", "159930", "512400", "516950", "512660", "563010"],
                    symbols_missing=["159201"],
                )
                payload["meta"].pop("symbols", None)
            if payload is None:
                fixture_api(route)
            else:
                route.fulfill(json=payload)

        page.route("**/api/v1/**", respond)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        expect(page.locator(".etf-equity-awaiting")).to_have_count(0)
        expect(page.locator(".etf-equity-caption")).to_contain_text("159201")
        browser.close()


def test_mixed_refresh_preserves_the_prior_coherent_curve():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors, state = [], {"simulations": 0, "polls": 0}
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_history_fixture(page, state, terminal="mixed")
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-status")).to_contain_text("价格口径不一致", timeout=15000)
        expect(page.locator(".etf-equity-stats")).to_contain_text("12,400")
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        assert state == {"simulations": 2, "polls": 1}
        assert errors == []
        browser.close()


def test_mixed_result_for_changed_inputs_does_not_reuse_an_old_curve():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"simulations": 0, "polls": 0}
        _install_history_fixture(page, state, terminal="mixed", interval=3000)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        page.locator("#etf-equity-initial-capital").fill("20000")
        page.locator("#etf-equity-initial-capital").dispatch_event("change")
        expect(page.locator("#etf-equity-status")).to_contain_text("无法生成曲线", timeout=15000)
        expect(page.locator("#etf-equity-canvas")).to_have_count(0)
        expect(page.locator(".etf-equity-awaiting")).to_be_visible()
        browser.close()


def test_wider_request_tracks_followup_job_before_finishing():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors, state = [], {"simulations": 0, "polls": 0}
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_history_fixture(page, state, terminal="wider")
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator(".etf-equity-stats")).to_contain_text("15,500", timeout=15000)
        assert state == {"simulations": 3, "polls": 2}
        assert errors == []
        browser.close()


def test_spa_navigation_aborts_pending_history_poll():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors, state = [], {"simulations": 0, "polls": 0}
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_history_fixture(page, state, interval=3000)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-status")).to_contain_text("历史数据更新中")
        navigate_with_sidebar(page, "知识百科")
        page.wait_for_url("**/knowledge-page")
        before = state["polls"]
        page.wait_for_timeout(3500)
        assert state["polls"] == before
        assert errors == []
        browser.close()


def test_live_quotes_wait_for_history_refresh_before_revaluing():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {"simulations": 0, "polls": 0}
        page.add_init_script("""(() => {
          const OriginalDate = Date;
          const fixed = OriginalDate.parse('2026-11-04T06:00:00Z');
          window.Date = class extends OriginalDate {
            constructor(...args) { super(...(args.length ? args : [fixed])); }
            static now() { return fixed; }
          };
        })();""")
        _install_history_fixture(page, state, interval=700)

        def live_quotes(route):
            payload = density_payload("/api/v1/etf/quotes")
            for item in payload["groups"][0]["items"]:
                item.update(
                    status="ok", source="eastmoney_direct", quote_time="2026-11-04T05:59:00Z"
                )
            route.fulfill(json=payload)

        page.route("**/api/v1/etf/quotes?**", live_quotes)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-status")).to_contain_text("历史数据更新中")
        assert state["simulations"] == 1
        expect(page.locator(".etf-equity-stats")).to_contain_text("14,500", timeout=15000)
        page.wait_for_timeout(500)
        assert state["polls"] == 2
        assert state["simulations"] == 3
        browser.close()
