"""Market comparison uses paired trading days and only known publications."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_equity_flow import NOW, parse, raw

from app.services import equity_flow, equity_flow_reader
from app.services.equity_flow_archive import record
from app.services.equity_relative_flow import compare_flows


def compare(stocks, etfs):
    return compare_flows(stocks[-1].day, stocks, {"SPY": etfs, "QQQ": [], "SOXX": []})[0]


def test_intersection_excludes_gaps_and_does_not_reach_back():
    stock = parse(
        raw("2026-12-04"),
        raw("2026-12-07"),
        raw("2026-12-08"),
        raw(totalAmount=201, totalSellAmount=160, largeSellAmount=110),
    )
    etf = parse(
        raw("2026-12-04"),
        raw("2026-12-07"),
        raw("2026-12-10"),
        raw(totalBuyAmount=60, largeBuyAmount=40, totalAmount=120),
    )
    result = compare(stock, etf)
    short, medium, long = result.windows
    assert result.status == "incomplete"
    assert [w.start for w in result.windows] == [
        date(2026, 12, 7),
        date(2026, 11, 30),
        date(2026, 11, 13),
    ]
    assert (short.count, medium.count, long.count) == (2, 3, 3)
    assert [d.spread_pp is None for d in result.days[-5:]] == [False, True, True, True, False]
    assert (short.weaker_days, short.stock_only_outflow, short.both_outflow) == (1, 1, 1)
    assert short.stock_pct.quantize(Decimal(".01")) == Decimal("-46.36")
    assert short.benchmark_pct.quantize(Decimal(".01")) == Decimal("-9.05")
    assert short.spread_pp.quantize(Decimal(".01")) == Decimal("-37.31")
    assert compare(stock, etf[:-1]).status == "not_current"
    assert not compare(stock, []).windows


def test_calendar_limit_and_equal_shares():
    rows = parse(raw("2026-01-02"))
    assert compare(rows, rows).status == "calendar_unavailable"
    rows = parse(raw("2026-01-08"))
    result = compare(rows, rows)
    assert [w.sessions for w in result.windows] == [5]
    assert result.windows[0].weaker_days == 0 and result.windows[0].spread_pp == 0
    assert result.windows[0].count == 1


def test_comparisons_reuse_each_series_and_reject_wrong_instrument(monkeypatch):
    calls = []

    async def get(kind, symbol):
        calls.append(symbol)
        return equity_flow_reader._response(kind, NOW, parse(raw()), as_of=NOW)

    monkeypatch.setattr(equity_flow, "read_series", get)
    with pytest.raises(ValueError):
        asyncio.run(equity_flow.market_flows(instrument_id="btc-usdt-perp"))
    with pytest.raises(ValueError):
        asyncio.run(equity_flow.market_flows(as_of=NOW.replace(tzinfo=None)))
    assert calls == []
    board = asyncio.run(equity_flow.market_flows(instrument_id="xmu-usdt"))
    assert len(calls) == len(set(calls)) == 8
    assert len(board.days) == 20
    assert board.days[0].day == date(2026, 11, 13)
    assert board.days[-1].net_pct == {r.symbol: r.net_pct for r in board.rows}
    assert board.days[-1].stocks_negative == board.days[-1].stocks_available == 5
    assert {x.benchmark for x in board.comparisons} == {"SPY", "QQQ", "SOXX"}
    spread = board.model_dump(mode="json")["comparisons"][0]["windows"][0]["spread_pp"]
    assert isinstance(spread, str) and Decimal(spread) == 0


def test_market_replay_excludes_later_funds_and_never_opens_current_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(equity_flow_reader, "app_paths", SimpleNamespace(data_dir=tmp_path))
    early = datetime(2026, 12, 11, 21, 30, tzinfo=UTC)
    later = early + timedelta(microseconds=1)
    assert record(tmp_path, "coinglass", "MU", early, parse(raw()))
    assert record(tmp_path, "coinglass", "SOXX", later, parse(raw()))

    def board(t):
        return asyncio.run(equity_flow.market_flows(instrument_id="xmu-usdt", as_of=t))

    first = board(early)
    initial = board(early - timedelta(microseconds=1))
    assert not initial.day and not initial.days
    assert first.days[-1].net_pct["SOXX"] is None
    assert first.as_of == early and all(x.status == "not_current" for x in first.comparisons)
    second = board(later)
    assert second.days[-1].net_pct["SOXX"] < 0
    assert second.days[-1].stocks_negative == second.days[-1].stocks_available == 1
    pair = next(x for x in second.comparisons if x.benchmark == "SOXX")
    assert pair.windows[-1].count == 1
    assert all(x.source.archived and x.source.fetched_at <= later for x in second.rows if x.count)


def test_daily_stock_denominator_excludes_etfs_fills_no_gaps_and_counts_zero(monkeypatch):
    histories = {
        "MU": parse(raw("2026-11-12"), raw("2026-12-10")),
        "ANT": parse(raw("2026-12-10", totalBuyAmount=60, totalAmount=121, mediumBuyAmount=30)),
        "SPY": parse(raw("2026-12-10"), raw()),
    }

    async def get(kind, symbol):
        return equity_flow_reader._response(kind, NOW, histories.get(symbol, []), as_of=NOW)

    monkeypatch.setattr(equity_flow, "read_series", get)
    board = asyncio.run(equity_flow.market_flows())
    assert len(board.days) == 20
    assert all(d.day not in {date(2026, 11, 12), date(2026, 11, 26)} for d in board.days)
    last, prior = board.days[-1], board.days[-2]
    assert not last.stocks_available and last.stocks_negative is None
    assert last.net_pct["MU"] is None and last.net_pct["SPY"] < 0
    assert prior.stocks_available == 2 and prior.stocks_negative == 1
    assert prior.net_pct["ANT"] == 0 and prior.net_pct["MU"] < 0
    assert prior.net_pct["NVDA"] is None
    assert isinstance(prior.model_dump(mode="json")["net_pct"]["MU"], str)


def test_legacy_cache_cannot_release_intraday_or_nontrading_rows(tmp_path):
    good = parse(raw())
    too_early = NOW - timedelta(microseconds=1)
    path = tmp_path / "flow.json"
    equity_flow_reader._publish(path, "coinglass", "MU", too_early, good)
    assert not equity_flow_reader._cached(path, "coinglass", "MU", NOW)[1]
    assert record(tmp_path, "coinglass", "MU", too_early, good)
    assert (
        equity_flow_reader.lookup(tmp_path, "coinglass", "MU", NOW, equity_flow_reader._validate)[1]
        == []
    )
    holiday = [good[0].model_copy(update={"day": date(2026, 11, 26)})]
    with pytest.raises(ValueError):
        equity_flow_reader._validate(holiday, "coinglass", NOW)
    assert equity_flow_reader._validate(good, "coinglass", NOW) == good


@pytest.mark.parametrize("replay", [False, True])
def test_market_dates_and_statistics_only_use_eligible_receipts(monkeypatch, replay):
    samples = {
        "WDC": ("ready", "2026-12-10"),
        "SPY": ("ready", "2026-12-10"),
        "AMD": ("ready", "2026-12-09"),
        "NVDA": ("stale", "2026-12-11"),
        "QQQ": ("stale", "2026-12-10"),
        "SOXX": ("unavailable", "2026-12-11"),
    }

    async def read(kind, symbol, *, as_of=None):
        assert as_of == (NOW if replay else None)
        status, day = samples.get(symbol, ("unavailable", None))
        rows = parse(raw(day)) if day else []
        state, rows = equity_flow_reader._response(kind, NOW, rows, archived=replay, as_of=NOW)
        state.status = status
        return state, rows

    monkeypatch.setattr(equity_flow, "read_series", read)

    def board():
        return asyncio.run(
            equity_flow.market_flows(instrument_id="xwdc-usdt", as_of=NOW if replay else None)
        )

    data = board()
    assert data.day == date(2026, 12, 10)
    latest = data.days[-1]
    assert latest.stocks_available == latest.stocks_negative == 1
    assert latest.net_pct["WDC"] == latest.net_pct["SPY"] < 0
    assert data.days[-2].net_pct["AMD"] < 0 and latest.net_pct["AMD"] is None
    assert latest.net_pct["QQQ"] is None
    pairs = {p.benchmark: p for p in data.comparisons}
    assert pairs["SPY"].windows[-1].count == 1
    assert pairs["QQQ"].status == "not_current" and not pairs["QQQ"].days
    peer = next(x for x in data.rows if x.symbol == "QQQ")
    assert peer.source.count == 1 and peer.net is None and peer.count == 0

    samples.update({s: ("stale", day) for s, (_, day) in samples.items()})
    empty = board()
    assert empty.day is None and not empty.days and not empty.comparisons
    assert len(empty.rows) == 8 and all(x.window_net is None for x in empty.rows)
