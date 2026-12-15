"""Display quote contracts; mocked source bytes, caller-owned backend."""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import capture_errors, install_fixture
from test_workbench_browser_contract import BASE_URL, capture_workbench


@pytest.mark.parametrize("state", ["fresh", "unavailable", "unsupported"])
def test_spot_last_price_kind_missing_and_terminal_readback(state):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_fixture(page, {})
        calls = []

        def quote(route):
            calls.append(route.request.url)
            route.fulfill(
                json={
                    "instrument_id": "xqqq-usdt",
                    "price_kind": "last",
                    "state": state,
                    "price": "657.12" if state == "fresh" else None,
                    "source": "okx:spot.ticker",
                    "ts_event": datetime.now(UTC).isoformat() if state == "fresh" else None,
                }
            )

        page.route("**/market-prices/quotes/latest?**", quote)
        page.goto(BASE_URL + "/indicators-page?instrument=xqqq-usdt&timeframe=1d")
        expect(page.locator("#analysis-quote-title")).to_have_text("现货最新成交价")
        expect(page.locator("#analysis-mark-price")).to_have_text(
            "657.12" if state == "fresh" else "—"
        )
        if state != "fresh":
            expect(page.locator("#analysis-mark-freshness")).to_have_text("尚无报价")
            expect(page.locator("#analysis-mark-next")).not_to_contain_text("历史报价")
        page.wait_for_timeout(300)
        count = len(calls)
        page.wait_for_timeout(1400)
        assert len(calls) == count and count > 0
        page.wait_for_function(
            "window.Chart?.getChart(document.querySelector('#analysis-vegas-chart'))"
        )
        labels = page.locator("#analysis-vegas-chart").evaluate(
            "c=>Chart.getChart(c).data.datasets.map(d=>d.label)"
        )
        assert labels == ["EMA12", "快轨 EMA144", "快轨 EMA169", "慢轨 EMA576", "慢轨 EMA676"]
        capture_workbench(page, "spot-quote-" + state)
        browser.close()


def test_pending_quote_survives_window_change_and_expires_without_refetch():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        install_fixture(page, {})
        errors = capture_errors(page)
        calls = []
        pending = []

        def quote(route):
            params = parse_qs(urlsplit(route.request.url).query)
            calls.append(params)
            if len(calls) == 1:
                route.fulfill(
                    json={
                        "instrument_id": "xqqq-usdt",
                        "price_kind": "last",
                        "state": "stale",
                        "price": "610.25",
                        "ts_event": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
                        "refresh_pending": True,
                    }
                )
            else:
                pending.append(route)

        page.route("**/market-prices/quotes/latest?**", quote)
        page.goto(BASE_URL + "/traditional/indicators?instrument=xqqq-usdt&timeframe=1d")
        price = page.locator("#analysis-mark-price")
        chip = page.locator("#analysis-mark-freshness")
        expect(price).to_have_text("—")
        expect(chip).to_have_text("尚无报价")
        expect(page.locator("#analysis-mark-next")).to_have_text("正在获取最新报价")
        page.locator('[data-dropdown-id="analysis-window"]').click()
        page.locator(".dropdown-item").filter(has_text="短窗").click()
        page.wait_for_timeout(200)
        assert len(calls) == 2 and len(pending) == 1
        assert calls[0]["prefer_live"] == ["true"] and "wait_ms" not in calls[0]
        assert calls[1]["prefer_live"] == ["false"] and calls[1]["wait_ms"] == ["3000"]
        expect(price).to_have_text("—")
        pending.pop().fulfill(
            json={
                "instrument_id": "xqqq-usdt",
                "price_kind": "last",
                "state": "fresh",
                "price": "657.12",
                "ts_event": page.evaluate("new Date().toISOString()"),
                "refresh_pending": False,
            }
        )
        expect(price).to_have_text("657.12")
        expect(chip).to_have_text("实时")
        page.clock.fast_forward(16000)
        expect(chip).to_have_text("尚无报价")
        expect(price).to_have_text("—")
        expect(page.locator("#analysis-mark-next")).to_have_text("正在获取最新报价")
        assert len(calls) == 3 and not errors
        capture_workbench(page, "spot-quote-expired")
        browser.close()


@pytest.mark.parametrize("failure", [None, "spot_quote_source_unavailable"])
def test_finished_stale_quote_stops_followups_and_hides_old_price(failure):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_fixture(page, {})
        errors = capture_errors(page)
        calls = []

        def quote(route):
            calls.append(route.request.url)
            route.fulfill(
                json={
                    "instrument_id": "xqqq-usdt",
                    "price_kind": "last",
                    "state": "stale",
                    "price": "610.25",
                    "ts_event": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
                    "refresh_pending": False,
                    "error_code": failure,
                }
            )

        page.route("**/market-prices/quotes/latest?**", quote)
        page.goto(BASE_URL + "/traditional/indicators?instrument=xqqq-usdt&timeframe=1d")
        expect(page.locator("#analysis-mark-price")).to_have_text("—")
        expect(page.locator("#analysis-mark-freshness")).to_have_text("尚无报价")
        expect(page.locator("#analysis-mark-next")).to_have_text("稍后自动重试")
        page.wait_for_timeout(1200)
        assert len(calls) == 1 and not errors
        browser.close()
