"""Both stock pages must bind each ETF chart to the selected cash instrument."""

import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from reference_fixtures import install_spot_fixtures
from test_analysis_workbench import capture_errors, install_fixture
from test_equity_flow import NOW, raw
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.integrations.equity_flow import parse_flow
from app.schemas.equity_flow import EquityFlowRead
from app.services import equity_flow, equity_flow_reader

STOCKS = {"WDC": -8, "AMD": 4, "NVDA": -6, "ANT": 2, "MU": -10}
ETFS = {"SPY": -2, "QQQ": 6, "SOXX": -4}
# Twenty actual US sessions ending Dec 11, excluding Thanksgiving.
DATES = [f"2026-11-{day}" for day in (13, 16, 17, 18, 19, 20, 23, 24, 25, 27, 30)] + [
    f"2026-12-{day:02d}" for day in (1, 2, 3, 4, 7, 8, 9, 10, 11)
]


def history(symbol, pct):
    # Different signs and magnitudes expose stale series after a SPA switch.
    # Each session turns over 100, so the paired window has the same net share.
    rows = []
    for i, day in enumerate(DATES):
        if (symbol == "ANT" and i < 5) or (symbol == "SPY" and i == 18):
            continue
        buy = 50 + pct // 2
        rows.append(
            raw(
                day,
                symbol=symbol,
                totalAmount=100,
                totalBuyAmount=buy,
                totalSellAmount=100 - buy,
                largeBuyAmount=buy - 20,
                mediumSellAmount=10,
                smallSellAmount=10,
                largeSellAmount=80 - buy,
            )
        )
    return parse_flow(json.dumps({"code": "0", "data": rows}).encode(), symbol, NOW)


@pytest.fixture
def publications(monkeypatch):
    histories = {s: history(s, v) for s, v in (STOCKS | ETFS).items()}

    async def series(kind, symbol):
        assert kind == "coinglass"
        return equity_flow_reader._response(kind, NOW, histories[symbol], as_of=NOW)

    monkeypatch.setattr(equity_flow, "read_series", series)
    reports = {}
    for symbol in STOCKS:
        iid = f"x{symbol.lower()}-usdt"
        state, rows = asyncio.run(series("coinglass", symbol))
        cash = EquityFlowRead(
            symbol=symbol,
            instrument_id=iid,
            status="partial",
            sources=[state],
            flows=rows,
            windows=[
                equity_flow.summarize(rows[-size:]) for size in (5, 10, 20, 60) if len(rows) >= size
            ],
        )
        board = asyncio.run(equity_flow.market_flows(instrument_id=iid))
        reports[iid] = cash.model_dump(mode="json"), board.model_dump(mode="json")
    return reports


def install_responses(page, publications):
    install_fixture(page, {})
    install_spot_fixtures(page)
    calls = []

    def respond(route):
        url = urlsplit(route.request.url)
        iid = parse_qs(url.query)["instrument_id"][0]
        cash, market = publications[iid]
        if url.path.endswith("/market"):
            calls.append(iid)
            route.fulfill(json=market)
        else:
            route.fulfill(json=cash)

    page.route("**/api/v1/analysis/equity-flows?*", respond)
    page.route("**/api/v1/analysis/equity-flows/market?*", respond)
    return calls


def check_pair(page, stock, etf):
    a, b = STOCKS[stock], ETFS[etf]
    page.locator(f"[data-eq-benchmark={etf}]").click()
    plot = page.locator("[data-eq-comparison-chart]")
    expect(plot).to_have_attribute(
        "aria-label", f"{stock} 与 {etf} 每日净额占成交额比例，左右键选择交易日"
    )
    expect(plot.locator("[data-pair-day]")).to_have_count(20)
    # Verify actual bar geometry too. A correct legend can coexist with a stale SVG.
    bars = plot.locator("[data-pair-day]").evaluate_all("""groups => groups.map(g => {
        const read = name => {
            const bar = g.querySelector("rect.eq-pair-"+name);
            return bar ? [Number(bar.getAttribute("y")),Number(bar.getAttribute("height"))] : null;
        };
        return [g.dataset.pairDay,read("stock"),read("etf")];
    })""")
    bound = max(abs(a), abs(b))

    def geometry(value):
        height = 100 * abs(value) / bound
        return [100 - height if value > 0 else 100, height]

    for index, (day, left, right) in enumerate(bars):
        assert day == DATES[index]
        for bar, value, gap in (
            (left, a, stock == "ANT" and index < 5),
            (right, b, etf == "SPY" and index == 18),
        ):
            if gap:
                assert bar is None
            else:
                assert bar == pytest.approx(geometry(value))
    expect(plot).to_have_attribute("data-day", DATES[-1])
    expect(page.locator("[data-pair-stock]")).to_have_text(f"{a:+}%")
    expect(page.locator("[data-pair-etf]")).to_have_text(f"{b:+}%")
    expect(page.locator("[data-pair-diff]")).to_have_text(f"{a - b:+} 个百分点")
    page.locator('[data-eq-open="relative-windows"]').click()
    table = page.locator("dialog[data-eq-drawer] table")
    counts = table.locator("tbody tr").evaluate_all(
        "rs=>rs.map(r=>Array.from(r.cells,c=>c.innerText))"
    )
    assert len(counts) == 3
    for row, n in zip(counts, (5, 10, 20), strict=True):
        common = n - int(etf == "SPY") - 5 * int(n == 20 and stock == "ANT")
        assert row == [
            f"近 {n} 日",
            DATES[-n],
            f"{common} / {n}",
            f"{a:+}%",
            f"{b:+}%",
            f"{a - b:+}",
            f"{common * int(a < b)} 天",
            f"{common * int(a < 0 <= b)} 天",
            f"{common * int(a < 0 and b < 0)} 天",
        ]
    page.locator("[data-eq-drawer-close]").click()
    if stock == "ANT":
        plot.press("Home")
        expect(page.locator("[data-pair-stock]")).to_have_text("—")
        expect(plot.locator("[data-active] .eq-pair-stock")).to_have_count(0)
        plot.press("End")
    if etf == "SPY":
        plot.press("ArrowLeft")
        expect(page.locator("[data-pair-etf]")).to_have_text("—")
        expect(page.locator("[data-pair-diff]")).to_have_text("—")
        expect(plot.locator("[data-active] .eq-pair-etf")).to_have_count(0)
        plot.press("End")


@pytest.mark.parametrize("view", ["indicators", "structure"])
def test_same_page_stock_and_benchmark_matrix(publications, view):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        calls = install_responses(page, publications)
        assert (
            page.goto(BASE_URL + f"/stocks/{view}?instrument=xwdc-usdt&timeframe=1d").status == 200
        )
        page.evaluate("window.originalDocument = true")
        selected = []
        for stock in STOCKS:
            iid = f"x{stock.lower()}-usdt"
            if not selected:
                page.locator("[data-equity-jump]").click()
            elif view == "indicators":
                page.locator(f'.instrument-pill[data-instrument-id="{iid}"]').click()
            else:
                page.locator("[data-dropdown-id=structure-instrument]").click()
                page.get_by_role("option").filter(has_text=stock).first.click()
            selected.append(iid)
            expect(page.locator(".eq-panel h3")).to_have_text(f"{stock} · 原股资金")
            flow = page.locator("[data-eq-chart=flow]")
            expect(flow).to_be_visible()
            # Even a few dollars must remain visible in a chart scaled to $100M.
            value = STOCKS[stock]
            label = f"{value:+}e-8" if abs(value) < 10 else "-1e-7"
            expect(flow.locator(".eq-reading .eq-sign")).to_have_text(label)
            ticks = flow.locator("svg text").all_text_contents()
            assert label.lstrip("+") in ticks and "0" in ticks and "-0" not in ticks
            expect(page.locator(".eq-total .eq-sign")).to_have_text(label)
            expect(page.locator("[data-eq-comparison-chart]")).to_have_count(0)
            page.locator("[data-market-toggle]").click()
            for etf in ETFS:
                check_pair(page, stock, etf)
            assert calls == selected and page.evaluate("window.originalDocument")
            capture_workbench(page, f"matrix-{view}-{stock}")
        assert not errors
        browser.close()


def test_mixed_stock_or_missing_session_never_draws_a_plausible_etf(publications):
    """The envelope and calendar are correct, but two nested series are from a different read."""
    from copy import deepcopy

    iid = "xwdc-usdt"
    _, good = publications[iid]
    bad = deepcopy(good)
    other = publications["xamd-usdt"][1]
    for pair in bad["comparisons"]:
        if pair["benchmark"] == "SOXX":
            pair.update(next(c for c in other["comparisons"] if c["benchmark"] == "SOXX"))
        if pair["benchmark"] == "SPY":
            pair["windows"][0]["count"] = 5  # One scheduled session is missing.
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        page.clock.install()
        install_responses(page, publications)
        requests = []

        def market(route):
            requests.append(route.request.url)
            route.fulfill(json=bad if len(requests) == 1 else good)

        url = "**/api/v1/analysis/equity-flows/market?*"
        page.route(url, market)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xwdc-usdt&timeframe=1d").status
            == 200
        )
        page.locator("[data-equity-jump]").click()
        page.locator("[data-market-toggle]").click()
        expect(page.locator("[data-eq-comparison-chart]")).to_be_visible()
        assert page.locator("[data-eq-benchmark]").all_text_contents() == ["QQQ"]
        check_pair(page, "WDC", "QQQ")
        capture_workbench(page, "matrix-protected")
        with page.expect_request(url, timeout=5000):
            page.clock.fast_forward(93000)
        expect(page.locator("[data-eq-benchmark]")).to_have_count(3)
        expect(page.locator("[data-eq-benchmark=QQQ]")).to_have_attribute("aria-pressed", "true")
        check_pair(page, "WDC", "SOXX")
        check_pair(page, "WDC", "SPY")
        capture_workbench(page, "matrix-restored")
        assert len(requests) == 2 and not errors
        browser.close()
