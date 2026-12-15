"""Exercise the two cash research panels across five instruments without external reads."""

from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from reference_fixtures import install_spot_fixtures
from test_analysis_workbench import capture_errors, install_fixture
from test_equity_sessions import FRIDAY, HOUR, hours, stocks
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.schemas.equity_flow import EquityFlowRead, SessionGapRead
from app.services.equity_sessions import session_gaps

STOCKS = ("WDC", "AMD", "NVDA", "ANT", "MU")


def weekend(stock):
    iid = f"x{stock.lower()}-usdt"
    end = FRIDAY + 75 * HOUR
    candles = hours(FRIDAY, 75)
    for c in candles:
        c.instrument_id = iid
    # The token rises Sat–Mon, but loses ground over the entire interval.
    last = candles[68]
    last.close = last.low = Decimal(99 - STOCKS.index(stock))
    if stock == "WDC":
        candles[12].volume = Decimal(0)
    return SessionGapRead(
        instrument_id=iid,
        symbol=stock,
        status="ready",
        as_of=end,
        token_through=end,
        prices_through=end.date(),
        rows=session_gaps(iid, candles, stocks(), end),
    ).model_dump(mode="json")


def setup(page, route_sessions):
    install_fixture(page, {})
    install_spot_fixtures(page)

    def cash(route):
        iid = parse_qs(urlsplit(route.request.url).query)["instrument_id"][0]
        route.fulfill(
            json=EquityFlowRead(
                instrument_id=iid, symbol=iid[1:-5].upper(), status="unavailable", sources=[]
            ).model_dump(mode="json")
        )

    page.route("**/analysis/equity-flows?*", cash)
    page.route("**/analysis/equity-flows/sessions?*", route_sessions)


@pytest.mark.parametrize("view", ["indicators", "structure"])
def test_five_stock_session_switch_gap_and_weekend_comparison(view):
    calls = []

    def respond(route):
        iid = parse_qs(urlsplit(route.request.url).query)["instrument_id"][0]
        calls.append(iid)
        route.fulfill(json=weekend(iid[1:-5].upper()))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        setup(page, respond)
        assert (
            page.goto(BASE_URL + f"/stocks/{view}?instrument=xwdc-usdt&timeframe=1d").status == 200
        )
        page.locator("[data-equity-jump]").click()
        host = page.locator("[data-eq-sessions]")
        for n, stock in enumerate(STOCKS):
            iid = f"x{stock.lower()}-usdt"
            if n and view == "indicators":
                page.locator(f'.instrument-pill[data-instrument-id="{iid}"]').click()
            elif n:
                page.locator("[data-dropdown-id=structure-instrument]").click()
                page.get_by_role("option").filter(has_text=stock).first.click()
            expect(page.locator(".eq-panel h3")).to_contain_text(stock)
            expect(host.locator("[data-session-day]")).to_have_count(0)
            page.locator("[data-session-toggle]").click()
            expect(host.locator("[data-session-source]")).to_contain_text(iid.upper())
            host.locator("[data-gap-filter=weekend]").click()
            row = host.locator("[data-session-day]")
            expect(row).to_have_count(1)
            expect(row.locator("td").nth(3)).to_have_text(f"-{n + 1}%")
            expect(row.locator("td").nth(4)).to_have_text("+43.24%")
            expect(row.locator("td").nth(5)).to_have_text("-2%")
            summary = host.locator("[data-session-summary]")
            expect(summary).to_contain_text(
                "暂无完整可比区间" if n == 0 else "整段 1 / 1 · 仅周末 0 / 1"
            )
            plot = row.locator("[data-session-hour]")
            shade = plot.locator("[data-session-weekend]")
            assert float(shade.get_attribute("width")) == pytest.approx(174 * 48 / 68)
            plot.hover(position={"x": 34, "y": 20})
            expect(plot).to_have_attribute("aria-valuenow", "12")
            reading = host.locator("[data-session-reading]")
            expect(reading).to_contain_text("2026-11-28 06:00 UTC · 纽约周末")
            expect(reading).to_contain_text("无成交" if n == 0 else "+12%")
            plot.press("End")
            expect(reading).to_contain_text(f"2026-11-30 14:00 UTC · 较核心收盘 -{n + 1}%")
            plot.press("Home")
            expect(reading).to_contain_text("2026-11-27 18:00 UTC · 核心收盘基准")
            assert calls == [f"x{s.lower()}-usdt" for s in STOCKS[: n + 1]]
            if stock == "NVDA":
                capture_workbench(page, f"weekend-{view}-{stock}")
        assert not errors
        browser.close()


def test_corrupt_hour_count_or_open_is_not_a_comparison():
    def corrupt(route):
        report = weekend("NVDA")
        row = report["rows"][0]
        if not calls:
            row["hourly_pct"][12] = None
        elif len(calls) == 1:
            row["stock_open"] = "52"
        elif len(calls) == 2:
            row["weekend_end_at"] = row["weekend_start_at"]
        calls.append(route.request.url)
        route.fulfill(json=report)

    calls = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        setup(page, corrupt)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xnvda-usdt&timeframe=1d").status
            == 200
        )
        page.locator("[data-equity-jump]").click()
        page.locator("[data-session-toggle]").click()
        rows = page.locator("[data-session-day]")
        retry = page.locator("[data-session-retry]")
        for _ in range(3):
            expect(retry).to_be_visible()
            expect(rows).to_have_count(0)
            with page.expect_response("**/analysis/equity-flows/sessions?*"):
                retry.click()
        expect(rows).to_have_count(2)
        assert len(calls) == 4 and not errors
        browser.close()
