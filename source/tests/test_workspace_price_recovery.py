"""Price references work without plans; recovery keeps network outside SQLite writer."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.market_candle_refresh import PreparedCandleRefresh
from app.services.trading_workspace import input_refresh
from app.services.trading_workspace.price_reference import price_reference

NOW = datetime(2026, 11, 19, tzinfo=UTC)


def row(days, **changes):
    return dict(
        ts_open=NOW - timedelta(days=days),
        open=Decimal("100"),
        high=Decimal("123.456789123456789"),
        low=Decimal("90"),
        close=Decimal("110"),
        source="gateio:futures.candlesticks",
        **changes,
    )


def test_reference_without_plan_preserves_decimal_and_excludes_forming():
    result = price_reference([row(2), row(1), row(0)], interval="1d", now=NOW)
    assert result["bar_count"] == 2
    assert result["levels"][0]["price"] == "123.456789123456789"
    assert result["last_bar_close"] == NOW.isoformat()
    assert "protective_stop" not in result


def test_response_chart_excludes_forming_bar():
    from app.api.v1.endpoints.trading_workspace import _adapt_published_to_contract

    instrument = SimpleNamespace(
        instrument_id="btc-usdt-perp",
        market="crypto",
        asset="BTC",
        venue="gateio",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        calendar_id="crypto-24x7",
    )
    now = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    closed = {**row(1), "ts_open": now - timedelta(days=1)}
    forming = {**row(0), "ts_open": now, "close": Decimal("99999")}
    payload = _adapt_published_to_contract(
        {},
        instrument=instrument,
        market="crypto",
        horizon="daily",
        interval="1d",
        closed_rows=[closed, forming],
    )
    assert len(payload["observations"]) == 1
    assert payload["observations"][0]["value"] == "110"


@pytest.mark.parametrize("break_kind", ["gap", "source", "invalid"])
def test_reference_never_bridges_missing_or_different_inputs(break_kind):
    rows = [row(4), row(3), row(1)]
    if break_kind == "source":
        rows = [row(3), row(2), {**row(1), "source": "other"}]
    if break_kind == "invalid":
        rows = [row(3), {**row(2), "high": Decimal("NaN")}, row(1)]
    result = price_reference(rows, interval="1d", now=NOW)
    assert result["bar_count"] == 1


@pytest.mark.asyncio
async def test_refresh_acquires_before_writer_and_commits_before_return(monkeypatch):
    events = []

    class Database:
        @asynccontextmanager
        async def session(self):
            events.append("read")
            yield object()
            events.append("read_closed")

        @asynccontextmanager
        async def writer_session(self):
            events.append("writer")
            yield object()
            events.append("committed")

    async def prepare(*args):
        assert "writer" not in events
        events.append("fetch")
        return PreparedCandleRefresh(
            instrument_id="btc-usdt-perp",
            timeframe="1d",
            limit=240,
            candles=(SimpleNamespace(**row(1)),),
            prior={},
            market_reference=("futures", "BTC_USDT", "usdt"),
            fetched_after=NOW,
        )

    async def apply(*args):
        assert events[-1] == "writer"
        events.append("apply")

    monkeypatch.setattr(input_refresh.settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(input_refresh, "prepare_candle_refresh", prepare)
    monkeypatch.setattr(input_refresh, "apply_candle_refresh", apply)
    await input_refresh.refresh_workspace_candles(
        Database(),
        SimpleNamespace(venue="gateio", instrument_id="btc-usdt-perp"),
        interval="1d",
        limit=240,
    )
    assert events == ["read", "fetch", "read_closed", "writer", "apply", "committed"]


@pytest.mark.asyncio
async def test_source_failure_never_enters_writer(monkeypatch):
    @asynccontextmanager
    async def session():
        yield object()

    async def fail(*args):
        raise RuntimeError("provider down")

    monkeypatch.setattr(input_refresh.settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(input_refresh, "prepare_candle_refresh", fail)
    database = SimpleNamespace(session=session)  # no writer: entering one would fail this test
    with pytest.raises(RuntimeError, match="provider down"):
        await input_refresh.refresh_workspace_candles(
            database,
            SimpleNamespace(venue="gateio", instrument_id="btc-usdt-perp"),
            interval="1d",
            limit=240,
        )
