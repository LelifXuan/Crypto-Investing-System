"""Display filters and disclosures retain inputs, identity and request scope.

All market values here are synthetic fixtures, never production publications.
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_command_palette_browser_contract import fixture_api, navigate_with_sidebar
from test_gold_direction_card import LONG_PAYLOAD
from test_macro_calendar_inline_browser import calendar_items
from test_workbench_browser_contract import BASE_URL, capture_workbench


def density_payload(path, body=None, *, version=1):
    if path == "/api/v1/gold/workbench":
        payload = deepcopy(LONG_PAYLOAD)
        payload["portfolio"].update(
            portfolio_total="10000", gold_current_value="500", policy_version=version
        )
        payload["chart_series_or_chart_token"]["count"] = 240
        return payload
    if path.startswith("/api/v1/gold/workbench/charts/"):
        return {
            "candles": [
                {
                    "ts_open": (datetime(2026, 3, 1, tzinfo=UTC) + timedelta(days=i)).isoformat(),
                    "open": 2000 + i,
                    "close": 2001 + i,
                    "high": 2003 + i,
                    "low": 1998 + i,
                    "volume": 1000 + i,
                }
                for i in range(240)
            ]
        }
    if path == "/api/v1/gold/derivatives":
        return deepcopy(LONG_PAYLOAD["derivatives"])
    if path == "/api/v1/gold/policy":
        return {"version": version}
    if path == "/api/v1/precompute/hint":
        return {"tasks": []}
    if path == "/api/v1/macro/calendar":
        return calendar_items()
    if path in {"/api/v1/etf/quotes", "/api/v1/etf/quotes/refresh"}:
        return {
            "source_status": "ok",
            "cache_status": "live",
            "updated_at": "2026-10-28T02:00:00Z",
            "groups": [
                {
                    "items": [
                        {
                            "code": code,
                            "market": market,
                            "last_price": "1.5",
                            "prev_close": "1.4",
                            "change_pct": "0.2",
                            "amount": "1000000",
                            "quote_time": "2026-10-28T02:00:00Z",
                        }
                        for code, market in [
                            ("563010", "SH"),
                            ("512660", "SH"),
                            ("516950", "SH"),
                            ("512400", "SH"),
                            ("159930", "SZ"),
                            ("561560", "SH"),
                            ("159201", "SZ"),
                        ]
                    ]
                }
            ],
        }
    if path == "/api/v1/ashare-etf/rebalance/plan":
        return {
            "deviation_summary": {
                "before_total_abs_deviation": "0.2",
                "after_total_abs_deviation": "0.1",
                "improvement_total_abs_deviation": "0.1",
            },
            "cash": {"cash_weight_after": "0.3"},
            "portfolio": {"turnover_amount": "1000", "trade_count": 0},
            "rows": [],
            "orders": [],
            "warnings": [],
        }
    if path in {"/api/v1/ashare-etf/simulation", "/api/v1/ashare-etf/equity-curve"}:
        return {
            "months": ["2026-08", "2026-09", "2026-10"],
            "series": [
                {
                    "cost_value": 10000 + i * 1000,
                    "total_value": 10200 + i * 1100,
                    "lump_sum_value": 10100 + i * 1050,
                }
                for i in range(3)
            ],
            "summary": {
                "months_simulated": 3,
                "final_total_value": "12400",
                "final_cost_value": "12000",
                "final_cash_value": "1000",
                "final_cashflow_value": "1800",
                "lump_sum_final_value": "12200",
            },
            "meta": {
                "source_status": "ok",
                "data_source": "fixture",
                "symbols": ["563010"],
                "fetched_at": "2026-10-28T02:00:00Z",
            },
        }
    return None


def install_density(page, state):
    def respond(route):
        path = urlsplit(route.request.url).path
        state.setdefault("reads", []).append(path)
        if path == "/api/v1/gold/policy":
            state["saved"] = route.request.post_data_json
            state["version"] = state.get("version", 1) + 1
        payload = density_payload(path, version=state.get("version", 1))
        if payload is None:
            fixture_api(route)
        else:
            route.fulfill(json=payload)

    page.route("**/api/v1/**", respond)


@pytest.mark.parametrize("width,height", [(2560, 1440), (1501, 900), (1280, 800)])
def test_etf_view_changes_keep_chart_inputs_and_do_not_create_requests(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(
            viewport={"width": width, "height": height}, reduced_motion="reduce"
        )
        state = {}
        install_density(page, state)
        page.goto(BASE_URL + "/ashare-etf-page")
        canvas = page.locator("#etf-equity-canvas")
        expect(canvas).to_be_visible()
        expect(page.locator(".etf-plan-summary")).to_have_count(1)
        expect(page.locator("#etf-status")).to_be_empty()
        market = page.get_by_role("region", name="ETF 标的与执行", exact=True)
        expect(market.locator("#etf-quote-clock")).to_be_visible()
        expect(market.locator(".etf-plan-summary")).to_have_count(1)
        expect(market.locator(".etf-mini-card")).to_have_count(7)
        # At 1501px the six-column overview used to overflow while the
        # execution table stayed contained. Check the actual visible cards.
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        assert market.locator(".etf-mini-card").evaluate_all("""cards => cards.every(card => {
          const box = card.getBoundingClientRect();
          return [...card.children].every(child => {
            const r = child.getBoundingClientRect();
            return r.left >= box.left - 1 && r.right <= box.right + 1;
          });
        })""")
        canvas.evaluate("el => window.densityCanvas=el")

        def etf_reads():
            return [
                path
                for path in state["reads"]
                if path.startswith(("/api/v1/etf/", "/api/v1/ashare-etf/"))
            ]

        before = etf_reads()
        for _ in range(8):
            page.locator('[data-etf-view="execution"]').click()
            expect(page.locator("#etf-workbench")).to_be_visible()
            page.locator('[data-etf-view="overview"]').click()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        assert etf_reads() == before
        assert canvas.evaluate("el => el===window.densityCanvas")
        page.locator('[data-etf-view="execution"]').click()
        field = page.locator('[data-symbol="563010.SH"][data-field="shares"]')
        field.fill("100")
        page.wait_for_timeout(900)
        expect(field).to_have_value("100")
        expect(field).to_be_focused()
        expect(page.locator('[data-etf-view="execution"]')).to_have_attribute(
            "aria-pressed", "true"
        )
        assert state["reads"].count("/api/v1/ashare-etf/rebalance/plan") == 2
        assert page.locator(".etf-summary-grid").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        capture_workbench(page, f"density-etf-execution-{width}")
        browser.close()


def test_etf_missing_history_has_one_notice_and_keeps_the_market_panel():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        state = {}
        install_density(page, state)

        def missing_history(route):
            state.setdefault("reads", []).append("/api/v1/ashare-etf/simulation")
            route.fulfill(
                json={
                    "months": [],
                    "series": [],
                    "summary": {"months_simulated": 0},
                    "meta": {
                        "source_status": "missing",
                        "symbols": ["563010"],
                        "symbols_missing": ["563010"],
                    },
                }
            )

        page.route("**/api/v1/ashare-etf/simulation", missing_history)
        page.goto(BASE_URL + "/ashare-etf-page")
        expect(page.locator(".etf-equity-awaiting")).to_contain_text("模拟结果尚未生成")
        expect(page.locator(".etf-equity-awaiting")).to_contain_text("563010")
        expect(page.locator(".etf-equity-awaiting")).to_have_count(1)
        expect(page.locator(".etf-equity-canvas-wrap, #etf-equity-canvas")).to_have_count(0)
        expect(page.locator(".etf-mini-card")).to_have_count(7)
        page.locator(".etf-data-details > summary").click()
        expect(page.locator("#etf-governance")).to_be_visible()
        expect(page.locator("#etf-governance")).to_have_count(1)
        assert state["reads"].count("/api/v1/ashare-etf/simulation") == 1
        browser.close()


def test_gold_disclosures_survive_refresh_save_and_reset_on_spa_entry():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
        state = {}
        install_density(page, state)
        page.goto(BASE_URL + "/gold-allocation-page")
        policy = page.locator('[data-gold-disclosure="policy"]')
        sources = page.locator('[data-gold-disclosure="sources"]')
        expect(page.locator(".gold-chart-grid canvas")).to_have_count(6)
        expect(policy).not_to_have_attribute("open", "")
        expect(sources).not_to_have_attribute("open", "")
        policy.locator("summary").click()
        sources.locator("summary").click()
        before = state["reads"].count("/api/v1/gold/workbench")
        policy.locator("summary").click()
        page.evaluate("window.dispatchEvent(new Event('online'))")
        page.wait_for_function("document.querySelector('.gold-chart-grid canvas') !== null")
        page.wait_for_timeout(300)
        policy.locator("summary").click()
        expect(page.locator("#gold-policy-form")).to_be_visible()
        expect(sources).to_have_attribute("open", "")
        assert state["reads"].count("/api/v1/gold/workbench") > before
        page.locator('[name="fixed_dip_add_amount"]').fill("100.123456789012345678")
        page.get_by_role("button", name="保存策略", exact=True).click()
        expect(policy.locator("summary")).to_contain_text("版本 2")
        assert state["saved"]["fixed_dip_add_amount"] == "100.123456789012345678"
        capture_workbench(page, "density-gold-expanded")
        page.locator('.app-sidebar [data-page-link="monitoring-overview"]').click()
        expect(page.locator(".macro-home-page")).to_be_visible()
        navigate_with_sidebar(page, "黄金配置")
        expect(policy).not_to_have_attribute("open", "")
        browser.close()


def test_calendar_filters_preserve_zero_date_precision_and_restore_history_links():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.set_fixed_time(datetime(2026, 10, 28, 10, tzinfo=UTC))
        state = {}
        install_density(page, state)
        page.goto(BASE_URL + "/macro-calendar-page")
        table = page.get_by_role("table", name="宏观事件明细")
        expect(table.get_by_role("button", name="查看 零值发布 上下文")).to_be_hidden()
        date_only = table.get_by_role("button", name="查看 FOMC会议结束日（时刻待核验） 上下文")
        expect(date_only).to_be_visible()
        expect(date_only).not_to_contain_text("00:00")
        before = state["reads"].count("/api/v1/macro/calendar")
        page.locator('[data-macro-records="all"]').click()
        zero = table.get_by_role("button", name="查看 零值发布 上下文")
        expect(zero).to_be_visible()
        expect(zero.locator("td").nth(2)).to_have_text("0")
        alignments = "cells => cells.map(cell => getComputedStyle(cell).textAlign)"
        assert table.locator("th").evaluate_all(alignments)[2:6] == ["right"] * 4
        assert zero.locator("td").evaluate_all(alignments) == [
            "left",
            "center",
            "right",
            "right",
            "right",
            "right",
            "center",
        ]
        assert "tabular-nums" in table.evaluate("el => getComputedStyle(el).fontVariantNumeric")
        zero.click()
        identity = zero.get_attribute("data-workbench-id")
        assert "inspect=" in page.url
        assert state["reads"].count("/api/v1/macro/calendar") == before
        page.goto(BASE_URL + "/macro-calendar-page?inspect=" + quote(identity, safe=""))
        expect(page.locator('[data-macro-records="all"]')).to_have_attribute("aria-pressed", "true")
        expect(page.get_by_role("button", name="查看 零值发布 上下文")).to_be_visible()
        capture_workbench(page, "density-calendar-all-records")
        browser.close()
