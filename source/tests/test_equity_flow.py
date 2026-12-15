"""US cash flow contracts. Never combine venues or infer an institutional position."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from app.integrations import equity_flow as provider
from app.integrations.equity_flow import parse_flow
from app.schemas.equity_flow import EquityPriceDay, SourceState, StockFlowDay
from app.services import equity_flow as flow
from app.services import equity_flow_reader as reader

NOW = datetime(2026, 12, 11, 21, 30, tzinfo=UTC)


def raw(day="2026-12-11", **changes):
    record = dict(
        symbol="MU",
        tradeDate=day,
        closePrice=12,
        totalAmount=101,
        totalBuyAmount=40,
        totalSellAmount=60,
        largeBuyAmount=20,
        largeSellAmount=10,
        mediumBuyAmount=10,
        mediumSellAmount=20,
        smallBuyAmount=10,
        smallSellAmount=30,
        unclassifiedAmount=0,
    )
    return {**record, **changes}


def parse(*rows, now=NOW):
    return parse_flow(json.dumps({"code": "0", "data": rows}).encode(), "MU", now)


def test_cutoff_decimal_split_and_unclassified():
    rows = parse(raw(), raw("2026-12-10"), raw(), now=NOW - timedelta(seconds=1))
    assert [r.day for r in rows] == [date(2026, 12, 10)]
    row = parse(raw(totalBuyAmount=41, unclassifiedAmount=1))[0]
    assert row.total.net == Decimal("-19")
    assert row.large.net == 10
    assert row.model_dump(mode="json")["total"]["net"] == "-19"
    body = json.dumps(dict(code=0, data=[raw()])).replace(
        '"closePrice": 12', '"closePrice": 12.123456789012'
    )
    assert parse_flow(body.encode(), "MU", NOW)[0].close == Decimal("12.123456789012")


@pytest.mark.parametrize(
    "change",
    [
        {"symbol": "AMD"},
        {"tradeDate": "2026-12-06"},
        {"totalAmount": 99},
        {"totalAmount": True},
        {"largeBuyAmount": 21},
        {"largeBuyAmount": 19},
        {"totalSellAmount": -1},
        {"totalBuyAmount": "40"},
        {"closePrice": None},
        {"closePrice": float("inf")},
    ],
)
def test_invalid_data_never_becomes_zero(change):
    with pytest.raises(ValueError):
        parse(raw(**change))


def test_conflicting_prints_and_no_closed_sessions():
    with pytest.raises(ValueError):
        parse(raw(), raw(closePrice=9))
    with pytest.raises(ValueError):
        parse(raw(), now=NOW - timedelta(minutes=1))


def bar(day, close, volume=10):
    return EquityPriceDay(
        day=date(2026, 12, day), open=11, low=10, high=14, close=close, volume=volume
    )


def test_price_join_excludes_sparse_records_and_gaps_from_divergence_only():
    observations = parse(*(raw(f"2026-12-{n:02d}") for n in (4, 7, 8, 9, 11)))
    prices = [bar(4, 11), bar(7, 12), bar(8, 12, 30), bar(9, 13), bar(11, 12)]
    rows = flow.annotate(observations, prices)
    assert rows[0].price_mismatch and rows[1].change_pct > 0
    assert rows[2].coverage_warning and rows[3].price_mismatch
    assert rows[-1].change_pct is None
    window = flow.summarize(rows)
    assert (window.net, window.negative, window.flagged) == (-100, 5, 3)
    assert (window.comparable, window.up_out, window.down_in, window.missing_sessions) == (
        1,
        1,
        0,
        1,
    )
    assert flow.summarize(flow.annotate(observations, [])).comparable == 0


def test_scoped_cache_handles_race_rolling_history_and_stale(tmp_path, monkeypatch):
    settings = SimpleNamespace(research_external_reads_enabled=True)
    monkeypatch.setattr(reader, "settings", settings)
    monkeypatch.setattr(
        reader, "app_paths", SimpleNamespace(cache_dir=tmp_path, data_dir=tmp_path / "data")
    )
    dates = sorted(flow._calendar_days(date(2026, 1, 2), date(2026, 2, 10)))
    history = parse(*(raw(d.isoformat()) for d in dates[:21]))
    calls = []

    async def fetch(symbol):
        calls.append(symbol)
        await asyncio.sleep(0.04)
        if len(calls) == 1:
            return history[:-1]
        if len(calls) in (2, 3):
            return history[1:]
        if len(calls) == 4:
            return history[:-1]
        raise TimeoutError

    monkeypatch.setitem(reader.READERS, "coinglass", (fetch, StockFlowDay))

    async def scenario():
        async def read(force=False):
            return await reader.read_series("coinglass", "MU", force)

        a, b = await asyncio.gather(read(), read())
        assert a == b and len(calls) == 1
        assert await read() == a
        for _ in range(2):
            state, rows = await read(True)
            assert rows == history and state.count == 21
        for _ in range(2):
            old, rows = await read(True)
            assert old.status == "stale" and old.fetched_at == state.fetched_at and rows == history
        # Opening the panel again should immediately reuse the last validated rows.
        assert (await read())[0].status == "stale" and len(calls) == 5
        settings.research_external_reads_enabled = False
        assert (await read(True))[1] == history
        missing, rows = await reader.read_series("coinglass", "AMD")
        assert missing.status == "unavailable" and not rows and len(calls) == 5
        with pytest.raises(ValueError):
            await reader.read_series("prices", "SPY")
        with pytest.raises(ValueError):
            await reader.read_series("coinglass", "../MU")

    asyncio.run(scenario())


def test_partial_read_and_exact_date_comparison(monkeypatch):
    calls = []

    async def read(kind, symbol, force=False):
        calls.append((kind, symbol))
        rows = []
        if kind == "coinglass" and symbol == "MU":
            rows = parse(
                *(
                    raw(d.isoformat())
                    for d in sorted(flow._calendar_days(date(2026, 11, 13), date(2026, 12, 11)))
                )
            )
        if kind == "coinglass" and symbol == "SPY":
            rows = parse(raw("2026-12-10"))
        return SourceState(
            source=kind,
            status="ready" if rows else "unavailable",
            count=len(rows),
            through=rows[-1].day if rows else None,
        ), rows

    monkeypatch.setattr(flow, "read_series", read)
    assert asyncio.run(flow.equity_flows("btc-usdt-perp")).status == "unsupported"
    assert not calls
    stock = asyncio.run(flow.equity_flows("xmu-usdt"))
    assert stock.status == "partial" and not stock.prices
    assert [w.count for w in stock.windows] == [5, 10, 20]
    assert stock.windows[-1].comparable == 0
    board = asyncio.run(flow.market_flows())
    peer = {p.symbol: p for p in board.rows}
    assert len(peer) == 8 and board.day == NOW.date()
    assert peer["MU"].net == -20 and peer["MU"].count == 20
    assert peer["SPY"].kind == "etf" and peer["SPY"].net is None
    assert peer["SPY"].source.through == date(2026, 12, 10)
    assert peer["AMD"].net is None and peer["AMD"].count == 0
    assert peer["MU"].window_start == date(2026, 11, 13)
    assert peer["MU"].missing_sessions == 0 and peer["MU"].large_negative == 0
    assert peer["MU"].window_net == -400
    assert peer["SPY"].window_net is None and peer["AMD"].window_net_pct is None


def test_market_short_history_weights_amounts_and_discloses_gaps(monkeypatch):
    rows = parse(
        raw("2026-12-09"),
        raw("2026-12-11", totalAmount=201, totalSellAmount=160, largeSellAmount=110),
    )

    async def read(kind, symbol):
        return SourceState(source=kind, status="ready", count=len(rows)), rows

    monkeypatch.setattr(flow, "read_series", read)
    item = asyncio.run(flow.market_flows()).rows[0]
    assert item.missing_sessions == 1 and item.count == 2
    assert item.large_negative == 1 and item.negative == 2
    assert item.window_net == -140
    assert item.window_net_pct.quantize(Decimal(".01")) == Decimal("-46.36")


async def test_recovery_after_forced_failure_does_not_promote_recent_cache(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return NOW + timedelta(seconds=tick[0])

    tick = [0]
    calls = []
    monkeypatch.setattr(
        reader, "app_paths", SimpleNamespace(cache_dir=tmp_path, data_dir=tmp_path / "data")
    )
    monkeypatch.setattr(reader, "settings", SimpleNamespace(research_external_reads_enabled=True))
    monkeypatch.setattr(reader, "datetime", Clock)
    monkeypatch.setattr(reader, "monotonic", lambda: tick[0])
    monkeypatch.setattr(reader, "_retry_after", {})

    async def fetch(symbol):
        calls.append(symbol)
        if len(calls) == 2:
            raise ValueError("invalid provider payload")
        await asyncio.sleep(0.01)
        return parse(raw(closePrice=10 + len(calls)))

    monkeypatch.setitem(reader.READERS, "coinglass", (fetch, StockFlowDay))

    async def read(force=False):
        return await reader.read_series("coinglass", "MU", force)

    first, rows = await read()
    assert first.status == "ready" and rows[0].close == 11
    tick[0] = 1
    assert (await read(True))[0].status == "stale"
    tick[0] = 90
    before, old = await read()
    assert before.status == "stale" and before.fetched_at == first.fetched_at and old == rows
    assert len(calls) == 2
    tick[0] = 92
    current, other = await asyncio.gather(read(), read())
    assert current == other == await read()
    assert current[0].status == "ready" and current[0].fetched_at > first.fetched_at
    assert current[1][0].close == 13 and len(calls) == 3
    replay, old = await reader.read_series("coinglass", "MU", as_of=first.fetched_at)
    assert old == rows and replay.fetched_at == first.fetched_at and len(calls) == 3


@pytest.mark.parametrize("failure", ["transport", "invalid", "cancel"])
async def test_stock_history_retries_only_transient_errors(monkeypatch, failure):
    requests = []

    def send(request):
        requests.append(request.url)
        if failure == "invalid":
            return httpx.Response(200, json={"code": 1, "data": []})
        if failure == "cancel":
            raise asyncio.CancelledError
        raise httpx.ReadError("temporary")

    monkeypatch.setattr(
        provider,
        "client_for_source",
        lambda key, **kw: httpx.AsyncClient(transport=httpx.MockTransport(send), **kw),
    )
    expected = {
        "transport": httpx.ReadError,
        "invalid": ValueError,
        "cancel": asyncio.CancelledError,
    }
    with pytest.raises(expected[failure]):
        await provider.fetch_stock_flow("QQQ")
    assert len(requests) == (3 if failure == "transport" else 1)
    assert len(set(requests)) == 1
