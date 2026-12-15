"""Scope, retry, availability and cleanup on the actual structure page."""

from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_equity_flow import parse, raw
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.schemas.equity_flow import EquityFlowRead, EquityPriceDay, SourceState
from app.services.equity_flow import summarize
from app.services.equity_flow_reader import READERS


def test_on_demand_cash_panel_recovery_and_mismatch_protection():
    payload = structure_payload()
    payload["snapshot"].update(timeframe="1h", instrument_id="xmu-usdt")
    calls = []
    empty = EquityFlowRead(
        instrument_id="xmu-usdt",
        symbol="MU",
        status="unavailable",
        sources=[SourceState(source=k, status="unavailable") for k in READERS],
    )
    flow = parse(
        raw("2026-12-08"),
        raw("2026-12-09", largeBuyAmount=10, mediumBuyAmount=20),
        raw("2026-12-10", totalBuyAmount=60, totalAmount=121, mediumBuyAmount=30),
        raw(),
    )
    flow[0].coverage_warning = True
    partial = empty.model_copy(deep=True)
    partial.status = "partial"
    partial.sources[0] = SourceState(
        source="coinglass", status="ready", count=len(flow), through=flow[-1].day
    )
    partial.prices = [
        EquityPriceDay(day=f.day, open="12", high="13", low="11", close="12", volume=25)
        for f in flow
    ]
    partial.sources = [
        SourceState(source="prices", status="ready", count=len(flow), through=flow[-1].day)
        if s.source == "prices"
        else s
        for s in partial.sources
    ]
    partial.flows = flow
    partial.windows = [summarize(flow)]

    def serve(route):
        query = parse_qs(urlsplit(route.request.url).query)
        calls.append(query)
        answer = {1: empty, 2: partial, 3: partial.model_copy(update={"symbol": "AMD"})}.get(
            len(calls), empty
        )
        if query["instrument_id"] == ["xamd-usdt"]:
            answer = empty.model_copy(update={"symbol": "AMD", "instrument_id": "xamd-usdt"})
        route.fulfill(json=answer.model_dump(mode="json"))

    def serve_bundle(route):
        instrument = parse_qs(urlsplit(route.request.url).query)["instrument_id"][0]
        payload["snapshot"]["instrument_id"] = instrument
        route.fulfill(json=payload)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/api/v1/structure/tab/bundle?*", serve_bundle)
        page.route("**/api/v1/analysis/equity-flows?*", serve)
        page.route(
            "**/api/v1/analysis/equity-flows/market?*",
            lambda r: r.fulfill(json={"day": None, "rows": [], "instrument_id": "xmu-usdt"}),
        )
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=1h").status == 200
        )
        candles = page.locator(".structure-chart-svg .structure-candle")
        expect(candles.first).to_be_visible()
        assert not calls
        page.locator("[data-equity-jump]").click()
        state = page.locator("[data-eq-status]")
        expect(state).to_contain_text("暂无可展示")
        expect(page.locator("[data-source], [data-eq-chart]")).to_have_count(0)
        refresh = page.locator("[data-eq-refresh]")
        refresh.click()
        expect(page.locator("[data-source=coinglass]")).to_contain_text("2026-12-11")
        plot = page.locator("[data-eq-chart=flow]")
        expect(plot).to_be_visible()
        page.locator("[data-eq-size=large]").click()
        plot.press("Home")
        expect(page.locator("[data-eq-distribution]")).to_contain_text("2026-12-08")
        split = page.locator("[data-eq-outflows]")
        expect(split.locator("summary")).to_contain_text("4 条中 3 天总净流出，其中 2 天大单净流入")
        split.locator("summary").click()
        expect(split).to_contain_text(
            "剔除 1 条待核对记录后，3 条中 2 天总净流出，其中 1 天大单净流入"
        )
        expect(split.locator("[data-eq-day]")).to_have_text(["2026-12-11", "2026-12-08"])
        expect(split).to_contain_text("覆盖偏低")
        split.locator("[data-eq-day]").first.click()
        expect(page.locator("[data-eq-distribution]")).to_contain_text("2026-12-11")
        expect(plot).to_contain_text("2026-12-11")
        expect(plot).to_contain_text("大单净额")
        expect(plot).to_be_focused()
        assert len(calls) == 2
        page.locator("[data-market-toggle]").click()
        expect(page.locator("[data-eq-market]")).to_contain_text("暂无同日可比数据")
        capture_workbench(page, "equity-flow-partial-ready")
        refresh.click()
        expect(state).to_contain_text("暂不可用")
        expect(plot).to_have_count(0)
        expect(page.locator(".eq-panel h3")).to_contain_text("MU")
        capture_workbench(page, "equity-flow-partial")
        assert len(calls) == 3
        assert all(q["instrument_id"] == ["xmu-usdt"] and "timeframe" not in q for q in calls)
        assert all(q["force"] == ["true"] for q in calls[1:])
        page.locator('[data-dropdown-id="structure-instrument"]').click()
        page.get_by_role("option").filter(has_text="AMD").first.click(timeout=4000)
        expect(page.locator(".eq-panel h3")).to_contain_text("AMD")
        expect(state).to_contain_text("暂无可展示")
        expect(plot).to_have_count(0)
        expect(page.locator("[data-eq-market]")).to_be_hidden()
        page.locator("[data-eq-close]").click()
        expect(page.locator("#equity-flows")).to_be_hidden()
        expect(candles.first).to_be_visible()
        assert not errors
        browser.close()


def test_retest_uses_only_receipts_visible_at_the_event():
    payload = structure_payload()
    snapshot = payload["snapshot"]
    snapshot.update(timeframe="4h", instrument_id="xmu-usdt")
    first = "2026-08-10T10:00:00Z"
    retest = "2026-08-10T14:00:00Z"
    snapshot["classic_patterns"].update(
        reversals=[],
        reversal_observations=[
            dict(
                instrument_id="xmu-usdt",
                timeframe="4h",
                pattern_type="double_top",
                stage="confirmed",
                variant="left_higher",
                confirmation_time=first,
                retest_time=retest,
                anchors=[
                    dict(time=payload["candles"][i]["ts_open"], price=price, role=role)
                    for i, price, role in [
                        (166, "121", "first_extreme"),
                        (188, "114", "neckline"),
                        (217, "119", "second_extreme"),
                    ]
                ],
                neckline_band={"low": "114", "high": "117"},
            )
        ],
    )
    calls = []

    def serve(route):
        q = parse_qs(urlsplit(route.request.url).query)
        calls.append(q)
        at = q.get("as_of", [None])[0]
        body = EquityFlowRead(
            instrument_id="xmu-usdt",
            symbol="MU",
            as_of=at,
            status="unavailable",
            sources=[SourceState(source=k, status="unavailable") for k in READERS],
        )
        if at != first:
            body.flows = parse(raw("2026-08-07"))
            body.status = "partial"
            body.windows = [summarize(body.flows)]
            body.sources[0] = SourceState(
                source="coinglass",
                status="ready",
                count=1,
                through=body.flows[0].day,
                fetched_at="2026-08-10T11:00:00.000001Z",
                archived=True,
            )
        route.fulfill(json=body.model_dump(mode="json"))

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        markets = []

        def serve_market(route):
            q = parse_qs(urlsplit(route.request.url).query)
            markets.append(q)
            dates = [f"2026-08-{n:02d}" for n in range(3, 8)]
            source = SourceState(
                source="coinglass",
                status="ready",
                archived=True,
                count=5,
                through="2026-08-07",
                fetched_at="2026-08-10T12:00:00Z"
                if len(markets) == 1
                else "2026-08-10T14:00:00.000001Z",
            )
            route.fulfill(
                json=dict(
                    day="2026-08-07",
                    instrument_id="xmu-usdt",
                    as_of=retest,
                    days=[
                        dict(
                            day=stamp,
                            stocks_negative=1,
                            stocks_available=1,
                            net_pct={"MU": "-0.0001", "AMD": None, "SPY": "0"},
                        )
                        for stamp in dates
                    ],
                    comparisons=[
                        dict(
                            benchmark="SPY",
                            status="incomplete",
                            days=[
                                dict(
                                    day=stamp,
                                    stock_pct="-0.0001",
                                    benchmark_pct="0",
                                    spread_pp="-0.0001",
                                )
                                for stamp in dates
                            ],
                            windows=[],
                        )
                    ],
                    rows=[
                        dict(
                            symbol="SPY", kind="etf", count=5, source=source.model_dump(mode="json")
                        ),
                        dict(
                            symbol="AMD", kind="equity", count=0, source={"status": "unavailable"}
                        ),
                        dict(
                            symbol="MU",
                            kind="equity",
                            count=5,
                            negative=5,
                            source=source.model_dump(mode="json"),
                        ),
                    ],
                )
            )

        page.route("**/api/v1/analysis/equity-flows/market?*", serve_market)
        page.route("**/api/v1/structure/tab/bundle?*", lambda route: route.fulfill(json=payload))
        page.route("**/api/v1/analysis/equity-flows?*", serve)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=4h").status == 200
        )
        page.locator(f'[data-flow-cutoff="{retest}"]').click(timeout=5000)
        expect(page.locator(".eq-panel h3")).to_contain_text("2026-08-10 14:00:00 UTC")
        expect(page.locator("[data-eq-chart=flow]")).to_be_visible()
        expect(page.locator("[data-eq-outflows] summary")).to_contain_text(
            "1 条中 1 天总净流出，其中 1 天大单净流入"
        )
        historical_market = page.locator("[data-market-toggle]")
        expect(historical_market).to_have_text("当时市场对照")
        historical_market.click()
        expect(page.locator("[data-eq-market]")).to_contain_text("2026-08-07")
        page.locator('[data-eq-open="market-days"]').click()
        drawer = page.locator("dialog[data-eq-drawer]")
        expect(drawer).to_be_visible()
        expect(drawer.locator("th")).to_have_text(
            ["交易日", "原股净流出 / 可用", "AMD", "MU", "ETF · SPY"]
        )
        expect(drawer.locator("tbody tr").first.locator("td")).to_have_text(
            ["2026-08-07", "1 / 1", "—", "微流出 (<0.01%)", "0%"]
        )
        page.locator("[data-eq-drawer-close]").click()
        expect(drawer).to_be_hidden()
        history = page.locator("[data-eq-comparison-chart]")
        expect(history).to_be_visible()
        expect(page.locator("[data-pair-run]")).to_contain_text("至少 5 个交易日")
        history.press("Home")
        expect(page.locator("[data-pair-run]")).to_contain_text("至少 1 个交易日")
        expect(history).to_have_attribute("data-day", "2026-08-03")
        expect(page.locator("[data-pair-diff]")).to_have_text("-0.0001 个百分点")
        assert len(markets) == 1
        historical_market.click()
        expect(history).to_have_count(0)
        historical_market.click()
        expect(page.locator("[data-eq-market]")).to_contain_text("市场对照暂不可用")
        expect(page.locator("[data-eq-market] table")).to_have_count(0)
        expect(history).to_have_count(0)
        assert markets == [{"instrument_id": ["xmu-usdt"], "as_of": [retest]}] * 2
        expect(page.locator("[data-eq-refresh]")).to_be_hidden()
        page.locator(f'[data-flow-cutoff="{first}"]').click()
        expect(page.locator("[data-eq-status]")).to_contain_text("暂无可核验")
        expect(page.locator("[data-eq-chart]")).to_have_count(0)
        expect(page.locator(".eq-panel")).not_to_contain_text("2026-08-07")
        expect(historical_market).to_be_hidden()
        page.locator(".eq-replay input").fill("2026-08-10T11:00")
        page.locator(".eq-replay button").click()
        # The test server returns a future receipt. Reject the complete response.
        expect(page.locator("[data-eq-status]")).to_contain_text("归档读取失败")
        expect(page.locator("[data-eq-chart]")).to_have_count(0)
        page.locator("[data-eq-latest]").click()
        expect(page.locator("[data-eq-chart=flow]")).to_be_visible()
        expect(page.locator("[data-market-toggle]")).to_be_visible()
        assert [q.get("as_of", [None])[0] for q in calls] == [
            retest,
            first,
            "2026-08-10T11:00:00.000Z",
            None,
        ]
        assert not errors
        browser.close()


def test_cash_history_older_date_and_size_follow_selection_without_refetch():
    from datetime import date

    from app.services.equity_flow import _calendar_days

    days = sorted(_calendar_days(date(2026, 1, 2), date(2026, 12, 11)))[:78]
    records = [raw(d.isoformat(), closePrice=100 + i) for i, d in enumerate(days)]
    # One small outflow opposite a much larger inflow puts a tick near zero.
    for rec, buy, sell in [(records[-2], 10000000, 10), (records[-1], 10, 500000)]:
        rec.update(
            largeBuyAmount=buy,
            largeSellAmount=sell,
            totalBuyAmount=buy + 20,
            totalSellAmount=sell + 50,
            totalAmount=buy + sell + 71,
        )
    flows = parse(*records)
    bundle = structure_payload()
    bundle["snapshot"].update(timeframe="4h", instrument_id="xmu-usdt")
    payload = EquityFlowRead(
        instrument_id="xmu-usdt",
        symbol="MU",
        status="partial",
        flows=flows,
        sources=[
            SourceState(source="coinglass", status="ready", count=len(days), through=days[-1])
        ],
        windows=[summarize(flows[-n:]) for n in (5, 10, 20, 60)],
    )
    calls = []

    def serve(route):
        calls.append(route.request.url)
        route.fulfill(json=payload.model_dump(mode="json"))

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/api/v1/structure/tab/bundle?*", lambda r: r.fulfill(json=bundle))
        page.route("**/api/v1/analysis/equity-flows?*", serve)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=4h").status == 200
        )
        page.locator("[data-equity-jump]").click()
        plot = page.locator("[data-eq-chart=flow]")
        split = page.locator("[data-eq-distribution]")
        expect(plot.locator("rect")).to_have_count(60)
        plot.press("Home")
        page.locator("[data-eq-size=large]").click()
        expect(split).to_contain_text(days[-60].isoformat())
        expect(plot.locator(".eq-reading")).to_contain_text("收盘 $118")
        page.locator("[data-eq-range='5']").click()
        expect(plot.locator("rect")).to_have_count(5)
        ticks = plot.locator('text[text-anchor="end"]')
        expect(ticks).to_have_text(["0.1", "0"])
        assert ticks.evaluate_all("""els => {
            const [a,b] = els.map(e => e.getBBox()).sort((a,b) => a.y-b.y);
            return a.y+a.height < b.y;
        }""")
        expect(split).to_contain_text(days[-1].isoformat())
        expect(page.locator("[data-eq-outflows] summary")).to_contain_text("5 条中")
        page.locator('[data-eq-open="history"]').click()
        expect(page.locator("dialog[data-eq-drawer] table")).to_be_visible()
        page.locator("dialog[data-eq-drawer] [data-eq-day]").last.click()
        expect(plot).to_be_focused()
        expect(plot.locator("rect")).to_have_count(len(days))
        expect(split).to_contain_text(days[0].isoformat())
        expect(plot.locator(".eq-reading")).to_contain_text("大单净额")
        plot.press("ArrowRight")
        expect(split).to_contain_text(days[1].isoformat())
        page.locator("[data-eq-size=medium]").click()
        expect(plot.locator(".eq-reading")).to_contain_text("收盘 $101")
        expect(page.locator("[data-eq-range='all']")).to_have_attribute("aria-pressed", "true")
        plot.press("End")
        expect(split).to_contain_text(days[-1].isoformat())
        assert len(calls) == 1 and not errors
        browser.close()


def test_live_wait_has_no_archive_preview_and_refresh_filters_stale_chart_inputs():
    bundle = structure_payload()
    bundle["snapshot"].update(timeframe="4h", instrument_id="xmu-usdt")

    def answer(stale):
        rows = parse(raw("2026-12-09", closePrice=13), raw("2026-12-10"))
        state = SourceState(
            source="coinglass",
            status="stale" if stale else "ready",
            through=rows[-1].day,
            count=2,
            archived=True,
            fetched_at="2026-12-11T11:00:00Z",
        )
        body = EquityFlowRead(
            instrument_id="xmu-usdt",
            symbol="MU",
            status="partial",
            flows=rows,
            windows=[summarize(rows)],
            sources=[state],
        ).model_dump(mode="json")
        body["sources"].extend(
            [
                dict(source="short_volume", status="ready", count=1, through="2026-12-10"),
                dict(source="prices", status="stale", count=1, through="2026-12-10"),
            ]
        )
        body["short_volume"] = [dict(short="3", total="5", day="2026-12-10")]
        body["prices"] = [dict(close="999", day="2026-12-10")]
        return body

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/api/v1/structure/tab/bundle?*", lambda r: r.fulfill(json=bundle))
        day = "2026-12-10"
        delayed = dict(status="stale", through=day, count=1)
        current = dict(status="ready", through=day, count=1)
        comparison = dict(
            day=day,
            instrument_id="xmu-usdt",
            rows=[
                dict(symbol="MU", kind="equity", count=1, source=current),
                dict(symbol="AMD", kind="equity", count=1, net="98700000000", source=delayed),
                dict(symbol="QQQ", kind="etf", count=1, source=delayed),
                dict(
                    symbol="WDC", kind="equity", count=0, source=dict(current, through="2026-12-09")
                ),
                dict(symbol="SPY", kind="etf", count=0, source=dict(current, through="2026-12-09")),
            ],
            days=[
                dict(
                    day="2026-12-09",
                    net_pct={"AMD": "-2", "QQQ": "-3", "WDC": "-4", "SPY": "5"},
                ),
                dict(
                    day=day,
                    stocks_available=2,
                    stocks_negative=2,
                    net_pct={"MU": "-1", "AMD": "-2", "QQQ": "-3", "WDC": "-4", "SPY": "5"},
                ),
            ],
            comparisons=[dict(benchmark="QQQ", status="ready", days=[], windows=[])],
        )
        page.route(
            "**/api/v1/analysis/equity-flows/market?*", lambda route: route.fulfill(json=comparison)
        )
        live = []
        page.route("**/api/v1/analysis/equity-flows?*", lambda route: live.append(route))
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=4h").status == 200
        )
        page.locator("[data-equity-jump]").click()
        status = page.locator("[data-eq-status]")
        wait = status.locator(".loading-pulse")
        expect(wait).to_be_visible()
        expect(page.locator("[data-eq-body]")).to_have_attribute("aria-busy", "true")
        # The previous live path requested a local archive after 350 ms.
        page.wait_for_timeout(500)
        assert len(live) == 1 and "archive_only" not in live[0].request.url
        expect(page.locator("[data-eq-chart]")).to_have_count(0)
        assert wait.evaluate("el=>getComputedStyle(el).animationName") == "skeletonShimmer"
        capture_workbench(page, "equity-flow-pending")
        live[0].fulfill(json=answer(False))
        plot = page.locator("[data-eq-chart=flow]")
        expect(plot).to_be_visible()
        expect(wait).to_have_count(0)
        expect(page.locator('[data-eq-open="history"]')).to_be_visible()
        page.locator("[data-eq-size=large]").click()
        plot.press("Home")
        expect(plot.locator(".eq-reading")).to_contain_text("收盘 $13")
        refresh = page.locator("[data-eq-refresh]")
        page.locator("[data-market-toggle]").click()
        market = page.locator("[data-eq-market]")
        drawer = page.locator("dialog[data-eq-drawer]")
        page.locator('[data-eq-open="market-days"]').click()
        expect(drawer.locator("td")).to_have_text(
            [
                day,
                "1 / 1",
                "-1%",
                "—",
                "—",
                "—",
                "—",
                "2026-12-09",
                "1 / 1",
                "—",
                "—",
                "-4%",
                "—",
                "+5%",
            ]
        )
        page.locator("[data-eq-drawer-close]").click()
        page.locator('[data-eq-open="market-table"]').click()
        expect(drawer.locator("tr").filter(has_text="WDC")).to_contain_text("2026-12-09 · 1 条")
        page.locator("[data-eq-drawer-close]").click()
        expect(market).not_to_contain_text("987")
        expect(market.locator("[data-eq-relative]")).to_have_count(0)
        page.emulate_media(reduced_motion="reduce")
        with page.expect_request("**/api/v1/analysis/equity-flows?*"):
            refresh.click()
        expect(wait).to_be_visible()
        assert wait.evaluate("el=>getComputedStyle(el).animationName") == "none"
        expect(page.locator('[data-eq-chart], [data-eq-open="history"]')).to_have_count(0)
        expect(market.locator("table")).to_have_count(0)
        live[1].fulfill(json=answer(False))
        expect(plot.locator(".eq-reading")).to_contain_text("收盘 $13")
        expect(plot.locator(".eq-reading")).to_contain_text("大单净额")
        page.locator('[data-eq-open="history"]').click()
        expect(page.locator("dialog[data-eq-drawer] table")).to_be_visible()
        page.locator("[data-eq-drawer-close]").click()
        with page.expect_request("**/api/v1/analysis/equity-flows?*"):
            refresh.click()
        live[2].fulfill(json=answer(True))
        expect(page.locator("[data-eq-body]")).to_have_attribute("aria-busy", "false")
        expect(page.locator("[data-eq-chart=volume]")).to_be_visible()
        expect(page.locator("[data-eq-chart=volume] .eq-price")).to_have_count(0)
        expect(
            page.locator(
                "[data-eq-chart=flow],[data-eq-outflows],[data-eq-distribution],"
                '[data-eq-open="history"]'
            )
        ).to_have_count(0)
        expect(wait).to_have_count(0)
        capture_workbench(page, "equity-flow-current-only")
        assert not errors
        browser.close()


def test_partial_stock_retries_once_without_interrupting_chart_or_replaying():
    from datetime import UTC, datetime

    bundle = structure_payload()
    bundle["snapshot"].update(timeframe="4h", instrument_id="xmu-usdt")
    flows = parse(*(raw(f"2026-12-{d:02d}") for d in (4, 7, 8, 9, 10, 11)))
    day = flows[-1].day

    def answer(missing=None, at=None):
        def source(name):
            return SourceState(
                source=name,
                status="stale" if name == missing else "ready",
                count=len(flows) if name == "coinglass" else 1,
                through=day,
                archived=True,
                fetched_at="2026-12-11T23:00:00Z",
            )

        return EquityFlowRead(
            instrument_id="xmu-usdt",
            symbol="MU",
            status="partial",
            as_of=at,
            flows=flows,
            windows=[summarize(flows)],
            prices=[dict(day=day, open="12", high="12", low="12", close="12", volume=3)],
            short_volume=[dict(day=day, short="3", total="5")],
            short_interest=[dict(day=day, short="3000")],
            sources=[source(name) for name in READERS if name != "eastmoney"]
            + [SourceState(source="eastmoney", status="unavailable")],
        ).model_dump(mode="json")

    calls = []

    def serve(route):
        calls.append(route)
        q = parse_qs(urlsplit(route.request.url).query)
        if len(calls) != 2:
            missing = None if len(calls) == 3 else "short_interest"
            route.fulfill(json=answer(missing, q.get("as_of", [None])[0]))

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.clock.install(time=datetime(2026, 12, 14, tzinfo=UTC))
        page.route("**/api/v1/structure/tab/bundle?*", lambda r: r.fulfill(json=bundle))
        path = "**/api/v1/analysis/equity-flows?*"
        page.route(path, serve)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=4h").status == 200
        )
        jump = page.locator("[data-equity-jump]")
        jump.click()
        flow = page.locator("[data-eq-chart=flow]")
        interest = page.locator("[data-eq-chart=interest]")
        expect(flow).to_be_visible()
        expect(interest).to_have_count(0)
        with page.expect_request(path, timeout=5000):
            page.clock.fast_forward(93000)
        expect(flow).to_be_visible()
        expect(page.locator("[data-eq-status] .loading-pulse")).to_have_count(0)
        page.locator("[data-eq-range='5']").click()
        page.locator("[data-eq-size=large]").click()
        page.locator("[data-eq-outflows] summary").click()
        flow.press("Home")
        calls[1].fulfill(json=answer())
        expect(interest).to_be_visible()
        expect(flow).to_be_focused()
        expect(flow.locator("rect")).to_have_count(5)
        expect(flow.locator(".eq-reading")).to_contain_text("大单净额")
        expect(page.locator("[data-eq-distribution]")).to_contain_text("2026-12-07")
        expect(page.locator("[data-eq-outflows] table")).to_be_visible()
        page.locator('[data-eq-open="history"]').click()
        expect(page.locator("dialog[data-eq-drawer] table")).to_be_visible()
        page.locator("[data-eq-drawer-close]").click()
        assert "force" not in calls[1].request.url
        # Only Eastmoney is missing on this fresh read. No repeat is needed.
        page.locator("[data-eq-refresh]").click()
        expect(interest).to_be_visible()
        page.clock.fast_forward(93000)
        assert len(calls) == 3
        page.locator(".eq-replay summary").click()
        page.locator(".eq-replay input").fill("2026-12-12T00:00")
        page.locator(".eq-replay button").click()
        expect(page.locator("[data-eq-latest]")).to_be_visible()
        expect(flow).to_be_visible()
        page.clock.fast_forward(93000)
        assert len(calls) == 4
        page.locator("[data-eq-latest]").click()
        expect(flow).to_be_visible()
        with page.expect_response(path, timeout=5000):
            page.clock.fast_forward(93000)
        expect(page.locator("[data-eq-body]")).to_have_attribute("aria-busy", "false")
        page.clock.fast_forward(93000)
        assert len(calls) == 6  # Still partial, no retry loop.
        page.locator("[data-eq-refresh]").click()
        expect(flow).to_be_visible()
        page.locator("[data-eq-close]").click()
        page.clock.fast_forward(93000)
        assert len(calls) == 7 and not errors
        browser.close()


@pytest.mark.parametrize("ticker", ["MU", "WDC", "AMD", "NVDA", "ANT"])
def test_partial_benchmarks_recover_once_keep_selection_and_stop_on_close(ticker):
    from datetime import UTC, datetime

    iid = f"x{ticker.lower()}-usdt"
    bundle = structure_payload()
    bundle["snapshot"].update(timeframe="4h", instrument_id=iid)
    day = "2026-12-11"
    flow = parse(raw())
    ready = dict(status="ready", through=day, count=1)
    stock = EquityFlowRead(
        instrument_id=iid,
        symbol=ticker,
        status="partial",
        sources=[SourceState(source="coinglass", **ready)],
        flows=flow,
        windows=[summarize(flow)],
    ).model_dump(mode="json")

    def market(missing):
        dates = [f"2026-12-{n:02d}" for n in range(7, 12)]
        stocks = [None, "0", "-0.0001", "-2", "-1"]
        peers = {
            "SPY": ["-4", None, "0", "0", "-2"],
            "QQQ": ["0", "-1", "0", None, "-3"],
            "SOXX": ["2", "-3", "-4", "0", "-4"],
        }

        def days(symbol):
            from decimal import Decimal

            return [
                dict(
                    day=stamp,
                    stock_pct=a,
                    benchmark_pct=b,
                    spread_pp=None if a is None or b is None else str(Decimal(a) - Decimal(b)),
                )
                for stamp, a, b in zip(dates, stocks, peers[symbol], strict=True)
            ]

        return dict(
            day=day,
            instrument_id=iid,
            rows=[
                dict(
                    symbol=s,
                    kind="equity" if s == ticker else "etf",
                    count=1,
                    source=dict(ready, status="stale") if s == missing else ready,
                )
                for s in (ticker, "SPY", "QQQ", "SOXX")
            ],
            days=[
                dict(
                    day=stamp,
                    stocks_available=int(stocks[i] is not None),
                    stocks_negative=1 if i >= 2 else 0,
                    net_pct={ticker: stocks[i], **{s: values[i] for s, values in peers.items()}},
                )
                for i, stamp in enumerate(dates)
            ],
            comparisons=[
                dict(benchmark=s, status="incomplete", days=days(s), windows=[]) for s in peers
            ],
        )

    requests = []

    def respond(route):
        requests.append(route)
        if len(requests) != 2:
            route.fulfill(json=market("SPY"))

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.clock.install(time=datetime(2026, 12, 14, tzinfo=UTC))
        page.route("**/api/v1/structure/tab/bundle?*", lambda r: r.fulfill(json=bundle))
        page.route("**/api/v1/analysis/equity-flows?*", lambda r: r.fulfill(json=stock))
        path = "**/api/v1/analysis/equity-flows/market?*"
        page.route(path, respond)
        assert (
            page.goto(BASE_URL + f"/stocks/structure?instrument={iid}&timeframe=4h").status == 200
        )
        page.locator("[data-equity-jump]").click()
        expect(page.locator("[data-eq-chart=flow]")).to_be_visible()
        toggle = page.locator("[data-market-toggle]")
        toggle.click()
        spy = page.locator("[data-eq-benchmark=SPY]")
        qqq = page.locator("[data-eq-benchmark=QQQ]")
        expect(qqq).to_be_visible()
        expect(spy).to_have_count(0)
        plot = page.locator("[data-eq-comparison-chart]")
        expect(plot).to_have_attribute("data-day", day)
        initial = "QQQ" if ticker == "ANT" else "SOXX"
        expect(plot).to_have_attribute(
            "aria-label", f"{ticker} 与 {initial} 每日净额占成交额比例，左右键选择交易日"
        )
        page.locator("[data-eq-benchmark=SOXX]").click()
        run = page.locator("[data-pair-run]")
        expect(run).to_contain_text(f"{ticker} 连续净流出 3 个交易日")
        expect(run).to_contain_text("SOXX 同向 2 天")
        assert run.evaluate("""el => {
            const top = el.getBoundingClientRect().top;
            return [...el.parentElement.querySelectorAll('.eq-pair-dates span')]
                .every(date => date.getBoundingClientRect().bottom < top);
        }""")
        expect(plot.locator("[data-in-run]")).to_have_count(3)
        plot.press("Home")
        expect(run).to_contain_text("连续天数未知")
        expect(plot.locator("[data-in-run]")).to_have_count(0)
        expect(plot).to_have_attribute("data-day", "2026-12-07")
        expect(plot.locator("[data-active] .eq-pair-stock")).to_have_count(0)
        expect(page.locator("[data-pair-stock]")).to_have_text("—")
        expect(page.locator("[data-pair-diff]")).to_have_text("—")
        expect(page.locator("[data-pair-status]")).to_have_text(f"{ticker} 缺失")
        plot.press("ArrowRight")
        expect(run).to_contain_text("当日净额为零")
        expect(page.locator("[data-pair-stock]")).to_have_text("0%")
        expect(plot.locator("[data-active] line.eq-pair-stock")).to_have_count(1)
        expect(page.locator("[data-pair-diff]")).to_have_text("+3 个百分点")
        with page.expect_request(path, timeout=5000):
            page.clock.fast_forward(93000)
        qqq.click()
        expect(plot).to_have_attribute("data-day", "2026-12-08")
        expect(page.locator("[data-pair-diff]")).to_have_text("+1 个百分点")
        plot.press("ArrowRight")
        expect(page.locator("[data-pair-stock]")).to_have_text("-0.0001%")
        expect(plot).to_have_attribute("aria-valuenow", "3")
        page.locator('[data-eq-open="relative-days"]').click()
        expect(page.locator("dialog[data-eq-drawer]")).to_contain_text("QQQ")
        requests[1].fulfill(json=market(None))
        expect(spy).to_be_visible()
        expect(qqq).to_have_attribute("aria-pressed", "true")
        expect(page.locator("dialog[data-eq-drawer]")).to_be_visible()
        page.locator("[data-eq-drawer-close]").click()
        expect(page.locator('[data-eq-open="relative-days"]')).to_be_focused()
        page.locator('[data-eq-open="market-days"]').click()
        expect(page.locator("dialog[data-eq-drawer] tbody")).to_contain_text("-2%")
        page.locator("[data-eq-drawer-close]").click()
        plot.focus()
        expect(plot).to_have_attribute("data-day", "2026-12-09")
        expect(page.locator("[data-pair-diff]")).to_have_text("-0.0001 个百分点")
        plot.locator('[data-pair-day="2026-12-10"] .eq-pair-band').hover()
        expect(page.locator("[data-pair-etf]")).to_have_text("—")
        expect(page.locator("[data-pair-status]")).to_have_text("QQQ 缺失")
        expect(page.locator("[data-pair-diff]")).to_have_text("—")
        plot.press("End")
        expect(plot).to_have_attribute("data-day", day)
        expect(run).to_contain_text("QQQ 同向 1 天")
        expect(run).to_contain_text("QQQ 缺 1 天")
        expect(run).to_contain_text(f"仅 {ticker} 净流出 1 天")
        spy.click()
        expect(plot).to_have_attribute("data-day", day)
        expect(run).to_contain_text(f"仅 {ticker} 净流出 2 天")
        expect(run).to_contain_text("SPY 同向 1 天")
        expect(run).not_to_contain_text("QQQ")
        capture_workbench(page, f"equity-market-recovered-{ticker}")
        page.clock.fast_forward(93000)
        assert len(requests) == 2
        toggle.click()
        toggle.click()
        expect(qqq).to_be_visible()
        expect(spy).to_have_count(0)
        toggle.click()
        page.clock.fast_forward(93000)
        assert len(requests) == 3 and not errors
        browser.close()
