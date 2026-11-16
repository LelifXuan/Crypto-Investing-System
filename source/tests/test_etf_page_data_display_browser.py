"""ETF prices and holdings curves must reflect the returned data."""

from copy import deepcopy
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api
from test_reference_density_browser import density_payload
from test_workbench_browser_contract import BASE_URL


def install_etf_data(
    page, *, missing=False, cash_only=False, simulation=None, reject_offset=False, plan=None
):
    def respond(route):
        path = urlsplit(route.request.url).path
        payload = density_payload(path)
        if (
            path == "/api/v1/ashare-etf/simulation"
            and reject_offset
            and route.request.post_data_json.get("params", {}).get("rebalance_offset_days") == 5
        ):
            route.fulfill(
                status=400,
                json={
                    "detail": "563010 在 2026-11-04 的持仓价格缺失，无法可靠回放；请先更新历史行情"
                },
            )
            return
        if path == "/api/v1/ashare-etf/simulation" and simulation is not None:
            payload = simulation
        elif path == "/api/v1/ashare-etf/simulation":
            payload["meta"].update(
                calculation_version="etf-simulation-decimal-input-v5",
                replay_start="2026-08-03",
                commission_rate="0.00025",
                min_commission="5",
                slippage_rate="0.001",
            )
        elif path == "/api/v1/etf/quotes":
            for item in payload["groups"][0]["items"]:
                item["last_price"] = {
                    "563010": "1.917",
                    "512660": "1.003",
                    "516950": "0.975",
                }.get(item["code"], "1.181")
                if item["code"] == "563010":
                    item["amount"] = None
        elif path == "/api/v1/ashare-etf/rebalance/plan":
            if plan is not None:
                payload = plan
            payload["deviation_summary"]["before_total_abs_deviation"] = None
            payload["portfolio"]["turnover_amount"] = None
        elif path == "/api/v1/ashare-etf/equity-curve":
            payload = {
                "labels": [] if missing else ["2026-11-02", "2026-11-03"],
                "total_value": []
                if missing
                else ["5000.00", "5000.00" if cash_only else "5191.70"],
                "summary": {
                    "current_total_value": "0"
                    if missing
                    else "5000.00"
                    if cash_only
                    else "5191.70",
                    "starting_total_value": "5000.00",
                    "peak_total_value": "5000.00" if cash_only else "5191.70",
                    "trough_total_value": "5000.00",
                    "max_drawdown_pct": "0",
                    "total_return_pct": "0" if cash_only else "0.03834",
                    "days_observed": 0 if missing else 2,
                },
                "meta": {
                    "source_status": "unavailable" if missing or cash_only else "ok",
                    "data_source": "sina_kline",
                    "price_basis": "unadjusted" if not missing and not cash_only else "unknown",
                    "symbols_with_data": [] if missing or cash_only else ["563010.SH"],
                    "symbols_missing": ["563010.SH"] if missing else [],
                },
                "warnings": [],
            }
        if payload is None:
            fixture_api(route)
        else:
            route.fulfill(json=payload)

    page.route("**/api/v1/**", respond)


@pytest.mark.parametrize("cash_only", [False, True])
def test_holdings_curve_displays_actual_returned_values(cash_only):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.add_init_script(
            """localStorage.setItem('ashare.etf.dca.rebalance.v1', JSON.stringify({
            holdingsCash: '5000', positions: %s
        }));"""
            % ("{}" if cash_only else "{'563010.SH': {shares: 100, costPrice: '1'}}")
        )
        install_etf_data(page, cash_only=cash_only)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        page.locator("#etf-equity-mode-holdings").click()
        expect(page.locator(".etf-equity-stat").first).to_contain_text(
            "5,000" if cash_only else "5,191.7"
        )
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        expect(page.locator(".etf-equity-awaiting")).to_have_count(0)
        chart = page.locator("#etf-equity-canvas").evaluate("""canvas => {
            const chart = window.Chart.getChart(canvas);
            return chart && {labels: chart.data.labels, values: chart.data.datasets[0].data};
        }""")
        assert chart == {
            "labels": ["2026-11-02", "2026-11-03"],
            "values": [5000, 5000 if cash_only else 5191.7],
        }
        browser.close()


def test_simulation_summary_uses_calendar_months_and_retains_initial_anchor():
    payload = density_payload("/api/v1/ashare-etf/simulation")
    payload["summary"].update(months_simulated=178, final_cost_value="182000")
    payload["series"] = [
        {
            "date": "2023-07-03",
            "cost_value": "10000",
            "total_value": "9966",
            "lump_sum_value": "182000",
        },
        {
            "date": "2023-07-07",
            "cost_value": "11000",
            "total_value": "10966",
            "lump_sum_value": "182000",
        },
        {
            "date": "2026-11-03",
            "cost_value": "182000",
            "total_value": "199187",
            "lump_sum_value": "221362",
        },
    ]
    payload["weeks"] = ["2023-07-07", "2026-11-03"]
    payload["weekly_series"] = payload["series"][1:]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page, simulation=payload)
        page.goto(BASE_URL + "/ashare-etf-page")
        card = page.locator(".etf-equity-stat").filter(has_text="策略累计投入")
        expect(card).to_contain_text("41 个自然月")
        expect(card).to_contain_text("4,439.02")
        expect(page.locator(".etf-equity-stat").filter(has_text="一次性投入 权益")).to_contain_text(
            "41 个自然月"
        )
        page.wait_for_function("""() => {
            const chart=window.Chart?.getChart(document.querySelector('#etf-equity-canvas'));
            return chart?.data.labels?.[0] === '2023-07-03';
        }""")
        chart = page.locator("#etf-equity-canvas").evaluate("""canvas => {
            const chart=window.Chart.getChart(canvas);
            return {labels: chart.data.labels, values: chart.data.datasets[0].data};
        }""")
        assert chart["labels"] == ["2023-07-03", "2023-07-07", "2026-11-03"]
        assert chart["values"] == [9966, 10966, 199187]
        browser.close()


@pytest.mark.parametrize("from_background", [False, True])
def test_discovery_does_not_display_a_curve_from_the_wrong_start_month(from_background):
    wide = density_payload("/api/v1/ashare-etf/simulation")
    wide["meta"].update(
        basket_listing_start="2025-02-27",
        history_snapshot_id="etf-history:new",
    )
    wide["summary"].update(months_simulated=83, final_total_value="999999")
    wide["series"] = [
        {"date": "2020-01-02", "cost_value": "10000", "total_value": "10000"},
        {"date": "2026-11-03", "cost_value": "180000", "total_value": "999999"},
    ]
    narrowed = deepcopy(wide)
    narrowed["series"][0]["date"] = "2025-02-27"
    narrowed["series"][-1]["total_value"] = "199187"
    narrowed["summary"].update(months_simulated=41, final_total_value="199187")
    held = []
    calls = []

    def simulation(route):
        calls.append(route.request.post_data_json["from_month"])
        if from_background and len(calls) == 1:
            missing = deepcopy(wide)
            missing["meta"].update(
                basket_listing_start=None,
                history_snapshot_id="missing:old",
                source_status="unavailable",
                history_refresh_job={"job_id": "discovery-job", "status": "queued"},
            )
            missing["series"] = []
            missing["summary"].update(
                months_simulated=0, final_total_value="0", final_cost_value="0"
            )
            route.fulfill(json=missing)
        elif len(calls) == (2 if from_background else 1):
            route.fulfill(json=wide)
        else:
            held.append(route)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page)
        page.route("**/api/v1/ashare-etf/simulation", simulation)
        page.route(
            "**/api/v1/refresh-jobs/discovery-job",
            lambda route: route.fulfill(json={"job_id": "discovery-job", "status": "success"}),
        )
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-from-month")).to_have_value("2025-02", timeout=15000)
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(50)
        assert held and calls[-1] == "2025-02-01"
        expect(page.locator("#etf-equity-canvas")).to_have_count(0)
        expect(page.locator(".etf-equity-stats")).not_to_contain_text("999,999")
        held[0].fulfill(json=narrowed)
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        expect(page.locator(".etf-equity-stats")).to_contain_text("199,187")
        browser.close()


def test_missing_holdings_history_stays_explicit():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.add_init_script("""localStorage.setItem('ashare.etf.dca.rebalance.v1', JSON.stringify({
            positions: {'563010.SH': {shares: 100, costPrice: '1'}}
        }));""")
        install_etf_data(page, missing=True)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        page.locator("#etf-equity-mode-holdings").click()
        expect(page.locator(".etf-equity-awaiting")).to_contain_text("等待历史数据")
        expect(page.locator("#etf-equity-canvas")).to_have_count(0)
        browser.close()


def test_empty_holdings_do_not_invent_an_account_balance():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        requests = []
        page.on(
            "request",
            lambda req: (
                requests.append(req.url) if req.url.endswith("/ashare-etf/equity-curve") else None
            ),
        )
        install_etf_data(page)
        page.goto(BASE_URL + "/ashare-etf-page")
        page.locator("#etf-equity-mode-holdings").click()
        expect(page.locator(".etf-equity-awaiting-title")).to_have_text("请填写持仓或现金")
        expect(page.locator("#etf-holdings-cash")).to_have_value("")
        assert not requests
        browser.close()


def test_cashflow_holdings_and_account_cash_are_separate_from_plan_cash():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.add_init_script("""localStorage.setItem('ashare.etf.dca.rebalance.v1', JSON.stringify({
            cashToInvest: '7000', positions: {'159201.SZ': {shares: 200, costPrice: '1.123'}}
        }));""")
        requests = []

        def capture(request):
            if request.url.endswith("/ashare-etf/equity-curve"):
                requests.append(request.post_data_json)

        page.on("request", capture)
        install_etf_data(page)
        page.goto(BASE_URL + "/ashare-etf-page")
        page.locator('[data-etf-view="execution"]').click()
        row = page.locator(".etf-combined-table tbody tr").filter(has_text="现金流ETF")
        expect(row.locator('[data-field="shares"]')).to_have_value("200")
        expect(row).to_contain_text("不参与调仓")
        page.locator("#etf-equity-mode-holdings").click()
        page.wait_for_function("""() => document.querySelector('#etf-holdings-cash') !== null""")
        assert page.locator("#etf-equity-generate").bounding_box()["width"] < 200
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        assert requests[-1]["cash"] == "0"
        assert requests[-1]["positions"] == [
            {"symbol": "159201.SZ", "code": "159201", "shares": 200, "cost_price": "1.123"}
        ]
        with page.expect_request(
            lambda req: (
                req.url.endswith("/ashare-etf/equity-curve")
                and req.post_data_json["cash"] == "250.25"
            )
        ):
            page.locator("#etf-holdings-cash").fill("250.25")
            page.locator("#etf-holdings-cash").dispatch_event("change")
        saved = page.evaluate("JSON.parse(localStorage.getItem('ashare.etf.dca.rebalance.v1'))")
        assert saved["cashToInvest"] == "7000" and saved["holdingsCash"] == "250.25"
        assert saved["positions"]["159201.SZ"]["costPrice"] == "1.123"
        browser.close()


def test_quote_prices_keep_three_decimals_and_missing_amount_is_not_zero():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page)
        page.goto(BASE_URL + "/ashare-etf-page")
        card = page.locator(".etf-mini-card").filter(has_text="563010")
        expect(card.locator(".etf-mini-price strong")).to_have_text("1.917")
        expect(
            card.locator(".etf-mini-metrics span").filter(has_text="成交额").locator("b")
        ).to_have_text("-")
        expect(
            page.locator(".etf-mini-card")
            .filter(has_text="512660")
            .locator(".etf-mini-price strong")
        ).to_have_text("1.003")
        expect(
            page.locator(".etf-summary-grid span").filter(has_text="执行前总偏离").locator("strong")
        ).to_have_text("-")
        expect(
            page.locator(".etf-summary-grid span").filter(has_text="换手金额").locator("strong")
        ).to_have_text("-")
        page.locator('[data-etf-view="execution"]').click()
        row = page.locator(".etf-combined-table tbody tr").filter(has_text="电信ETF")
        expect(row.locator(".etf-locked-price")).to_have_text("1.917")
        browser.close()


def test_failed_changed_parameters_do_not_leave_the_old_curve_as_the_new_result():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page, reject_offset=True)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        offset = page.locator("#etf-equity-offset-days")
        offset.fill("5")
        offset.dispatch_event("change")
        expect(page.locator("#etf-equity-status")).to_contain_text("持仓价格缺失")
        expect(page.locator("#etf-equity-canvas")).to_have_count(0)
        expect(page.locator(".etf-equity-awaiting-title")).to_have_text("无法生成曲线")
        expect(page.locator("#etf-equity-offset-days")).to_have_value("5")
        page.locator("#etf-equity-offset-days").fill("0")
        page.locator("#etf-equity-offset-days").dispatch_event("change")
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        browser.close()


def test_cashflow_frequency_follows_the_selected_execution_strategy():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-equity-frequency")).to_contain_text("周定投")
        expect(page.locator(".etf-scope-note").first).to_contain_text("现金流ETF按周定投")
        expect(page.locator(".etf-mini-card--cashflow .etf-cashflow-fixed")).to_have_text("周定投")
        page.locator('[data-etf-view="execution"]').click()
        expect(page.locator('[data-dropdown-id="etf-mode"]')).to_contain_text("周度定投+季度调仓")
        page.locator('[data-dropdown-id="etf-mode"]').click()
        with page.expect_response(
            lambda response: (
                response.url.endswith("/ashare-etf/simulation")
                and response.request.post_data_json["params"]["frequency"] == "month"
            )
        ):
            page.get_by_role("option", name="月度定投+季度调仓", exact=True).click()
        expect(page.locator(".etf-scope-note").first).to_contain_text("现金流ETF按月定投")
        expect(page.locator("#etf-equity-frequency")).to_contain_text("月定投")
        page.locator('[data-etf-view="overview"]').click()
        expect(page.locator(".etf-mini-card--cashflow .etf-cashflow-fixed")).to_have_text("月定投")
        page.locator("#etf-equity-frequency").click()
        with page.expect_response(
            lambda response: (
                response.url.endswith("/ashare-etf/simulation")
                and response.request.post_data_json["params"]["frequency"] == "week"
            )
        ):
            page.get_by_role("option", name="周定投", exact=True).click()
        expect(page.locator(".etf-equity-strategy-note").first).to_contain_text(
            "周定投在本周结束后计入"
        )
        page.locator('[data-etf-view="execution"]').click()
        expect(page.locator('[data-dropdown-id="etf-mode"]')).to_contain_text("周度定投+季度调仓")
        browser.close()


def test_saved_legacy_weekly_mode_is_read_as_quarterly():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.add_init_script("""localStorage.setItem('ashare.etf.dca.rebalance.v1', JSON.stringify({
            mode: 'weekly_dca_monthly_rebalance', cashToInvest: 8200
        }));""")
        install_etf_data(page)
        page.goto(BASE_URL + "/ashare-etf-page")
        page.locator('[data-etf-view="execution"]').click()
        expect(page.locator('[data-dropdown-id="etf-mode"]')).to_contain_text("周度定投+季度调仓")
        expect(page.locator("#etf-equity-frequency")).to_contain_text("周定投")
        assert page.locator("#etf-cash").input_value() == "8200"
        browser.close()


def test_plan_weights_and_contribution_are_displayed_consistently():
    plan = density_payload("/api/v1/ashare-etf/rebalance/plan")
    plan["rows"] = [
        {
            "symbol": "563010.SH",
            "target_weight": 0.12,
            "action": "SELL",
            "trade_shares": 100,
        }
    ]
    plan["review_status"] = "review"
    plan["contribution"] = {
        "total": "7000.00",
        "halo_cash": "6000.00",
        "cashflow_cash": "1000.00",
        "cashflow_price": "1.50",
        "cashflow_shares": 600,
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page, plan=plan)
        page.goto(BASE_URL + "/ashare-etf-page")
        card = page.locator(".etf-mini-card").filter(has_text="563010")
        expect(card).to_contain_text("HALO目标")
        expect(card).to_contain_text("12%")
        expect(page.locator(".etf-equity-strategy-note").first).to_contain_text("6:1")
        expect(page.locator("#etf-plan-summary")).to_contain_text("HALO 6,000")
        expect(page.locator("#etf-plan-summary")).to_contain_text("现金流 ETF 预计买入 600 份")
        page.locator('[data-etf-view="execution"]').click()
        row = page.locator(".etf-combined-table tbody tr").filter(
            has=page.locator('[data-symbol="563010.SH"]')
        )
        expect(row).to_contain_text("12%")
        expect(page.locator(".etf-combined-table thead")).to_contain_text("HALO目标权重")
        browser.close()


def test_plan_request_uses_total_contribution_and_the_selected_review_offset():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        requests = []
        page.on(
            "request",
            lambda req: (
                requests.append(req.post_data_json)
                if req.url.endswith("/ashare-etf/rebalance/plan")
                else None
            ),
        )
        install_etf_data(page)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-cash")).to_be_visible()
        page.locator("#etf-cash").fill("7000")
        page.locator("#etf-cash").dispatch_event("input")
        page.locator("#etf-equity-offset-days").fill("2")
        page.locator("#etf-equity-offset-days").dispatch_event("change")
        page.wait_for_function(
            """() => document.querySelector('#etf-equity-offset-days')?.value === '2'"""
        )
        with page.expect_request(lambda req: req.url.endswith("/ashare-etf/rebalance/plan")):
            page.locator("#etf-cash").dispatch_event("input")
        assert any(
            request.get("period_cash_to_invest") == "7000"
            and request.get("rebalance_offset_days") == 2
            for request in requests
        )
        browser.close()


def test_incomplete_history_explains_why_the_curve_stops_early():
    payload = density_payload("/api/v1/ashare-etf/simulation")
    payload["warnings"] = ["历史行情未同步，曲线截至共同可用日期 2026-11-03"]
    payload["meta"]["source_status"] = "stale"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page, simulation=payload)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator(".etf-equity-caption")).to_contain_text(
            "历史行情未同步，曲线截至共同可用日期 2026-11-03"
        )
        browser.close()


@pytest.mark.parametrize("live", [True, False])
def test_chart_identifies_live_valuation_or_quote_unavailability(live):
    payload = density_payload("/api/v1/ashare-etf/simulation")
    payload["meta"].update(
        valuation_kind="intraday_quote" if live else "daily_close",
        valuation_observed_at="2026-11-04T05:59:00+00:00" if live else None,
        valuation_sources=["eastmoney_direct"] if live else [],
        intraday_quote_unavailable=not live,
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page, simulation=payload)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator(".etf-equity-caption")).to_contain_text(
            "盘中估值 东方财富" if live else "盘中报价暂不可用，显示最近收盘价"
        )
        expect(page.locator("#etf-equity-canvas")).to_be_visible()
        browser.close()


def test_stale_quote_background_refresh_is_retried_without_waiting_five_minutes():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page)
        reads = []

        def quote_response(route):
            reads.append(1)
            payload = density_payload("/api/v1/etf/quotes")
            if len(reads) == 1:
                payload.update(source_status="stale", cache_status="stale", refresh_enqueued=True)
            else:
                payload.update(source_status="ok", cache_status="live", refresh_enqueued=False)
            route.fulfill(json=payload)

        page.route("**/api/v1/etf/quotes?**", quote_response)
        page.goto(BASE_URL + "/ashare-etf-page")
        page.wait_for_function(
            """() => document.querySelector('#etf-quote-clock')?.textContent.includes('行情更新')"""
        )
        page.wait_for_timeout(3500)
        assert len(reads) >= 2
        assert "旧行情" not in page.locator("#etf-quote-clock").inner_text()
        browser.close()


def test_leaving_etf_page_cancels_pending_quote_retry():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_etf_data(page)
        reads = []

        def stale_quote(route):
            reads.append(1)
            payload = density_payload("/api/v1/etf/quotes")
            payload.update(source_status="stale", cache_status="stale", refresh_enqueued=True)
            route.fulfill(json=payload)

        page.route("**/api/v1/etf/quotes?**", stale_quote)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator("#etf-quote-clock")).to_contain_text("旧行情")
        page.locator('.app-sidebar [data-page-link="knowledge-base"]').click()
        page.wait_for_url("**/knowledge-page")
        page.wait_for_timeout(2500)
        assert len(reads) == 1
        browser.close()
