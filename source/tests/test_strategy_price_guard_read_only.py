"""A strategy read must not write a live quote outside the SQLite writer gate."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from test_live_mark_background_refresh import INSTRUMENT
from test_live_mark_background_refresh import quote_runtime as quote_runtime

from app.db.models.market import MarkPrice
from app.integrations.gateio import GateIOPublicClient
from app.repositories.market_repository import MarketRepository
from app.services import market as market_module
from app.services.market import MarketService
from app.services.strategy_unified.price_guard import _guard_cached_strategy


@pytest.mark.asyncio
async def test_live_price_guard_returns_quote_without_writing_on_read(quote_runtime, monkeypatch):
    manager, _cache, _tasks = quote_runtime
    monkeypatch.setattr(market_module.settings, "market_data_provider", "gateio")
    calls = []
    closes = []
    close_client = GateIOPublicClient.aclose

    async def fetch_contract(self, settle, symbol):
        assert not manager._write_lock.locked()
        calls.append((settle, symbol))
        return {"mark_price": Decimal("103555.125")}

    async def close(self):
        closes.append(True)
        await close_client(self)

    monkeypatch.setattr(GateIOPublicClient, "get_futures_contract", fetch_contract)
    monkeypatch.setattr(GateIOPublicClient, "aclose", close)
    published = {
        "market_decision_snapshot": {
            "snapshot_id": "published:1",
            "price": "100000.00",
            "price_as_of": "2026-08-29T00:00:00Z",
            "price_source": "published-candle",
        },
        "unified_state": {"permission": "allow"},
        "trade_decision": {"side": "NONE"},
    }
    original = deepcopy(published)
    async with manager.session() as session:
        guarded, _ = await _guard_cached_strategy(
            MarketRepository(session),
            INSTRUMENT,
            published,
        )
    async with manager.session() as session:
        count = await session.scalar(select(func.count()).select_from(MarkPrice))
    assert calls == [("usdt", "BTC_USDT")]
    assert guarded["price_freshness"] == "fresh"
    assert Decimal(str(guarded["unified_state"]["current_price"])) == Decimal("103555.125")
    assert guarded["market_decision_snapshot"] == original["market_decision_snapshot"]
    assert guarded["price_source"] == "gateio:futures.contracts"
    assert published == original
    assert count == 0
    assert closes == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["future", "zero", "nonfinite", "missing_timestamp", "over_60s"])
async def test_invalid_or_stale_quote_cannot_grant_permission(case, monkeypatch):
    now = datetime.now(UTC)
    mark = SimpleNamespace(mark_price=Decimal("103555"), source="test", ts_event=now)
    if case == "future":
        mark.ts_event = now + timedelta(minutes=1)
    elif case == "zero":
        mark.mark_price = Decimal("0")
    elif case == "nonfinite":
        mark.mark_price = Decimal("NaN")
    elif case == "missing_timestamp":
        mark.ts_event = None
    else:
        mark.ts_event = now - timedelta(seconds=60, milliseconds=500)

    async def quote(self, instrument_id, prefer_live=True, *, persist_live=True):
        assert persist_live is False
        return mark

    monkeypatch.setattr(MarketService, "get_best_mark", quote)
    published = {
        "unified_state": {"permission": "allow"},
        "trade_decision": {"permission": "allow"},
        "opportunity_decisions": {"1d": {"permission": "allow", "entry_zone": [100, 101]}},
    }
    original = deepcopy(published)
    guarded, _ = await _guard_cached_strategy(object(), INSTRUMENT, published)
    assert guarded["unified_state"]["permission"] == "no_trade"
    assert guarded["trade_decision"]["permission"] == "no_trade"
    assert guarded["trade_decision"]["status"] == (
        "PRICE_STALE" if case == "over_60s" else "PRICE_UNAVAILABLE"
    )
    assert published == original


@pytest.mark.asyncio
async def test_cancelled_quote_read_closes_client(monkeypatch):
    started = asyncio.Event()
    closed = []

    async def waiting_quote(self, instrument_id, prefer_live=True, *, persist_live=True):
        started.set()
        await asyncio.Event().wait()

    async def close(self):
        closed.append(True)

    monkeypatch.setattr(MarketService, "get_best_mark", waiting_quote)
    monkeypatch.setattr(GateIOPublicClient, "aclose", close)
    task = asyncio.create_task(_guard_cached_strategy(object(), INSTRUMENT, {}))
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("side", "price", "stop", "invalidated"),
    [
        ("LONG", "100.000000000000000002", "100.000000000000000001", False),
        ("LONG", "100.000000000000000001", "100.000000000000000002", True),
        ("SHORT", "100.000000000000000001", "100.000000000000000002", False),
        ("SHORT", "100.000000000000000002", "100.000000000000000001", True),
    ],
)
async def test_live_invalidation_compares_exact_decimal_prices(
    side, price, stop, invalidated, monkeypatch
):
    async def quote(self, instrument_id, prefer_live=True, *, persist_live=True):
        return SimpleNamespace(mark_price=Decimal(price), source="test", ts_event=datetime.now(UTC))

    monkeypatch.setattr(MarketService, "get_best_mark", quote)
    guarded, crossed = await _guard_cached_strategy(
        object(),
        INSTRUMENT,
        {"unified_state": {}, "trade_decision": {"side": side, "invalidation": stop}},
    )
    assert crossed is invalidated
    if invalidated:
        assert guarded["trade_decision"]["permission"] == "no_trade"
