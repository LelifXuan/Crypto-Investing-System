"""Playwright checks for the confirmed ETF and protection-cost user flows."""

import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from test_btc_derivatives_overview_browser import install
from test_btc_option_iv import cost_dashboard

from app.schemas.etf_simulation import EtfSimulationParams
from app.services.ashare_etf_simulation import (
    ALL_HALO_CODES,
    CASHFLOW_CODE,
    NavSeries,
    run_simulation,
)


def _simulation(body):
    start, end = date(2025, 2, 20), date(2025, 3, 7)
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    days = [day for day in days if day.weekday() < 5]
    nav = {
        code: NavSeries(code, "SZ", [(day, 1.0) for day in days])
        for code in (*ALL_HALO_CODES, CASHFLOW_CODE)
    }
    result = run_simulation(
        nav_by_code=nav,
        from_month=date.fromisoformat(body["from_month"]),
        to_date=date.fromisoformat(body["to_date"]),
        now=datetime(2026, 11, 5, tzinfo=UTC),
        params=EtfSimulationParams.model_validate(body["params"]),
    )
    result["meta"].update(data_source="fixture", price_basis="unadjusted")
    return result


def _stale_quotes():
    return {
        "source_status": "partial",
        "cache_status": "stale",
        "updated_at": "2026-11-04T07:00:00Z",
        "groups": [
            {
                "items": [
                    {
                        "code": code,
                        "market": "SZ" if code.startswith("1") else "SH",
                        "last_price": "1.000",
                        "prev_close": "0.990",
                        "status": "ok",
                        "quote_time": "2026-11-04T07:00:00Z",
                        "amount": "1000000",
                    }
                    for code in (*ALL_HALO_CODES, CASHFLOW_CODE)
                ]
            }
        ],
    }


def _capture(page, name):
    output = Path(os.getenv("WORKBENCH_SCREENSHOT_DIR", "tests/screenshots"))
    output.mkdir(parents=True, exist_ok=True)
    # Drain a scroll queued by the preceding click before aligning the capture.
    page.evaluate("""async () => {
      scrollTo({top: scrollY, behavior: 'instant'});
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      scrollTo({top: 0, behavior: 'instant'});
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    }""")
    page.screenshot(path=str(output / name), full_page=True)


def test_stale_etf_preview_has_real_plan_costs_and_seven_etf_curve(base_url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("""localStorage.setItem('ashare.etf.dca.rebalance.v1',
          JSON.stringify({cashToInvest:'1407', positions:{}}));""")

        def route_api(route):
            path = urlsplit(route.request.url).path
            if path == "/api/v1/etf/quotes":
                route.fulfill(json=_stale_quotes())
            elif path == "/api/v1/ashare-etf/simulation":
                route.fulfill(json=_simulation(route.request.post_data_json))
            else:
                route.continue_()

        page.route("**/api/v1/**", route_api)
        with page.expect_response(lambda r: "/ashare-etf/rebalance/plan" in r.url) as plan_wait:
            response = page.goto(base_url + "/ashare-etf-page", wait_until="domcontentloaded")
            assert response.status == 200
        plan_response = plan_wait.value
        assert plan_response.status == 200
        assert plan_response.request.post_data_json["cashflow_price"] == "1.000"
        plan = plan_response.json()
        assert plan["contribution"]["cashflow_shares"] == 100
        assert plan["contribution"]["cashflow_estimated_total"] == "105.10"
        summary = page.locator("#etf-plan-summary")
        expect(summary).to_contain_text("佣金万 2.5")
        expect(summary).to_contain_text("单边滑点千 1")
        expect(summary).to_contain_text("开盘后请核对价格和实际费用")
        expect(summary).to_contain_text("现金流 ETF 预计买入 100 份")
        expect(page.locator("#etf-equity-curve")).to_contain_text("实际回测起始 2025-02-27")
        expect(page.locator("#etf-equity-curve")).to_contain_text("属于事后对照")
        page.wait_for_function("""() => {
          const chart=window.Chart?.getChart(document.querySelector('#etf-equity-canvas'));
          return chart?.data.labels?.[0] === '2025-02-27';
        }""")
        page.locator('[data-etf-view="execution"]').click()
        cashflow_row = page.locator("#etf-workbench tr").filter(has_text="现金流ETF")
        expect(cashflow_row).to_contain_text("105.1")
        _capture(page, "confirmed-etf-preview.png")
        assert not errors
        browser.close()


def test_btc_cost_uses_observed_price_and_never_old_threshold_labels(base_url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for bucket, premium, expected in (
            ("30D", 800, "1%"),
            ("60D", 1600, "2%"),
            ("90D", 3200, "4%"),
        ):
            payload = cost_dashboard(premium).model_dump(mode="json")
            payload["selection"]["maturity_bucket"] = bucket
            state = {"payload": payload}
            page.unroute_all(behavior="wait")
            install(page, state)
            response = page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
            assert response.status == 200
            cost_axis = page.locator('[data-axis="hedge_cost"]')
            expect(cost_axis).to_contain_text(f"{bucket} Put 保护报价估算 {expected}")
            expect(cost_axis).to_contain_text("暂不评价贵便宜")
            expect(page.locator(".btc-maturity-table")).to_be_visible()
            text = page.locator("body").inner_text()
            assert not any(
                label in text for label in ("保护成本偏低", "保护成本偏高", "保护成本处于常态区间")
            )
            _capture(page, f"confirmed-btc-{bucket}.png")
        assert not errors
        browser.close()


def test_btc_slow_maturity_refresh_keeps_previous_price_with_previous_label(base_url):
    previous = cost_dashboard(1600).model_dump(mode="json")
    next_payload = cost_dashboard(800).model_dump(mode="json")
    next_payload["selection"]["maturity_bucket"] = "30D"
    pending = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install(page, {"payload": previous})

        def dashboard_route(route):
            query = parse_qs(urlsplit(route.request.url).query)
            if query.get("maturity_bucket") == ["30D"]:
                pending.append(route)
            else:
                route.fulfill(json=previous)

        page.route("**/api/v1/btc-derivatives/dashboard?*", dashboard_route)
        page.goto(base_url + "/btc-derivatives-page", wait_until="domcontentloaded")
        axis = page.locator('[data-axis="hedge_cost"]')
        expect(axis).to_contain_text("60D Put 保护报价估算 2%")
        page.get_by_role("button", name="目标期限").click()
        page.get_by_role("option", name="30D", exact=True).click()
        for _ in range(100):
            if pending:
                break
            page.wait_for_timeout(50)
        assert pending
        expect(axis).to_contain_text("60D Put 保护报价估算 2%")
        pending[0].fulfill(json=next_payload)
        expect(axis).to_contain_text("30D Put 保护报价估算 1%")
        browser.close()
