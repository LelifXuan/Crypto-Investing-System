"""A delayed REST quote cannot replace a newer streaming quote."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import test_live_mark_background_refresh as quote_support
from sqlalchemy import func, select

from app.api.v1.endpoints import market_prices
from app.cache.market_cache import MarketCache
from app.db.models.market import MarkPrice
from app.integrations.gateio import GateIOPublicClient

INSTRUMENT = quote_support.INSTRUMENT
quote_runtime = quote_support.quote_runtime


async def test_stream_update_wins_during_rest_fetch(quote_runtime, monkeypatch):
    _manager, cache, tasks = quote_runtime
    entered, resume = asyncio.Event(), asyncio.Event()

    async def provider(self, settle, symbol):
        entered.set()
        await resume.wait()
        return {"mark_price": Decimal("100")}

    monkeypatch.setattr(GateIOPublicClient, "get_futures_contract", provider)
    market_prices._schedule_live_mark_refresh(INSTRUMENT, persist_live=False)
    await asyncio.wait_for(entered.wait(), timeout=3)
    streamed = {
        "instrument_id": INSTRUMENT,
        "mark_price": "120",
        "source": "ws",
        "ts_event": datetime.now(UTC).isoformat(),
    }
    await cache.set_mark(INSTRUMENT, streamed)
    resume.set()
    await asyncio.wait_for(tasks.started[-1], timeout=3)
    assert await cache.get_mark(INSTRUMENT) == streamed


async def test_persistent_request_joins_inflight_read_only_fetch(quote_runtime, monkeypatch):
    manager, _cache, tasks = quote_runtime
    entered, resume = asyncio.Event(), asyncio.Event()
    calls = []

    async def provider(self, settle, symbol):
        calls.append(symbol)
        entered.set()
        await resume.wait()
        return {"mark_price": Decimal("100")}

    monkeypatch.setattr(GateIOPublicClient, "get_futures_contract", provider)
    market_prices._schedule_live_mark_refresh(INSTRUMENT, persist_live=False)
    await asyncio.wait_for(entered.wait(), timeout=3)
    market_prices._schedule_live_mark_refresh(INSTRUMENT, persist_live=True)
    resume.set()
    await asyncio.wait_for(tasks.started[-1], timeout=3)
    assert len(calls) == 1
    async with manager.session() as reader:
        assert await reader.scalar(select(func.count()).select_from(MarkPrice)) == 1


async def test_persistence_requested_while_publication_waits_is_not_lost(
    quote_runtime, monkeypatch
):
    manager, cache, tasks = quote_runtime
    entered, resume = asyncio.Event(), asyncio.Event()

    async def provider(self, settle, symbol):
        entered.set()
        await resume.wait()
        return {"mark_price": Decimal("100")}

    monkeypatch.setattr(GateIOPublicClient, "get_futures_contract", provider)
    market_prices._schedule_live_mark_refresh(INSTRUMENT, persist_live=False)
    await asyncio.wait_for(entered.wait(), timeout=3)
    async with cache._lock:
        resume.set()
        await asyncio.sleep(0.05)
        market_prices._schedule_live_mark_refresh(INSTRUMENT, persist_live=True)
    await asyncio.wait_for(tasks.started[-1], timeout=3)
    async with manager.session() as reader:
        assert await reader.scalar(select(func.count()).select_from(MarkPrice)) == 1


@pytest.mark.parametrize("change", ["stream", "evict", "bulk_evict", "clear", "aba"])
async def test_cache_revision_detects_updates_and_evictions(change):
    cache = MarketCache()
    original = {"mark_price": "1", "source": "test"}
    await cache.set_mark(INSTRUMENT, original)
    version = await cache.mark_version(INSTRUMENT)
    if change == "stream":
        await cache.set_mark(INSTRUMENT, {"mark_price": "2"})
    elif change == "evict":
        await cache.clear_mark(INSTRUMENT)
    elif change == "bulk_evict":
        await cache.clear_marks([INSTRUMENT])
    elif change == "clear":
        await cache.clear()
    else:
        await cache.set_mark(INSTRUMENT, {"mark_price": "2"})
        await cache.set_mark(INSTRUMENT, original)
    before = await cache.get_mark(INSTRUMENT)
    assert not await cache.set_mark_if_version(INSTRUMENT, {"mark_price": "3"}, version)
    assert await cache.get_mark(INSTRUMENT) == before
