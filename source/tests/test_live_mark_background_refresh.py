"""Exercise the real quote service, repository and scheduled refresh together."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints import market_prices
from app.cache.market_cache import MarketCache
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import MarkPrice
from app.integrations.gateio import GateIOPublicClient
from app.services import market as market_module

INSTRUMENT = "btc-usdt-perp"


class RefreshTasks(dict):
    """Retain task references after scheduler cleanup, including fast failures."""

    def __init__(self):
        super().__init__()
        self.started = []

    def __setitem__(self, key, task):
        self.started.append(task)
        super().__setitem__(key, task)


@pytest.fixture
async def quote_runtime(tmp_path, monkeypatch):
    manager = DatabaseManager()
    manager._engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'quotes.db'}")
    manager._session_factory = async_sessionmaker(manager.engine, expire_on_commit=False)
    await manager.create_schema()
    async with manager.writer_session() as session:
        session.add(
            Instrument(
                instrument_id=INSTRUMENT,
                venue="gateio",
                symbol="BTC_USDT",
                asset_class="perpetual",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("1"),
            )
        )
    cache = MarketCache()
    monkeypatch.setattr(market_prices, "db_manager", manager)
    monkeypatch.setattr(market_prices, "market_cache", cache)
    monkeypatch.setattr(market_module, "market_cache", cache)
    monkeypatch.setattr(market_module.settings, "market_stream_prefer_ws_cache", True)
    tasks = RefreshTasks()
    monkeypatch.setattr(market_prices, "_live_mark_refresh_tasks", tasks)
    monkeypatch.setattr(market_prices, "_live_mark_refresh_next_allowed", {})
    try:
        yield manager, cache, tasks
    finally:
        for task in tasks.started:
            task.cancel()
        await asyncio.gather(*tasks.started, return_exceptions=True)
        await manager.disconnect()


async def read_quote(manager, *, persist_live):
    async with manager.session() as session:
        return await market_prices.get_latest_mark(
            instrument_id=INSTRUMENT,
            prefer_live=True,
            persist_live=persist_live,
            session=session,
            _=None,
        )


@pytest.mark.parametrize("persist_live", [False, True])
@pytest.mark.parametrize("has_history", [False, True])
async def test_background_quote_refresh_reaches_next_read(
    quote_runtime,
    monkeypatch,
    caplog,
    persist_live,
    has_history,
):
    manager, cache, tasks = quote_runtime
    if has_history:
        async with manager.writer_session() as session:
            session.add(
                MarkPrice(
                    instrument_id=INSTRUMENT,
                    mark_price=Decimal("83024.6"),
                    source="fixture:historical",
                    ts_event=datetime.now(UTC) - timedelta(days=6),
                )
            )
    calls = []

    async def fetch_contract(self, settle, symbol):
        # A network request must never run while the SQLite writer gate is held.
        assert not manager._write_lock.locked()
        calls.append((settle, symbol))
        return {"mark_price": Decimal("103555.125")}

    monkeypatch.setattr(GateIOPublicClient, "get_futures_contract", fetch_contract)
    with caplog.at_level("INFO", logger=market_prices.__name__):
        first = await read_quote(manager, persist_live=persist_live)
        assert (first is not None) == has_history
        task = tasks.started[-1]
        # A repeat read joins an active task or respects its completion cooldown.
        market_prices._schedule_live_mark_refresh(INSTRUMENT, persist_live=persist_live)
        assert tasks.started == [task]
        await asyncio.wait_for(task, timeout=3)
        refreshed = await read_quote(manager, persist_live=persist_live)
    assert calls == [("usdt", "BTC_USDT")]
    assert refreshed.mark_price == Decimal("103555.125")
    assert (datetime.now(UTC) - refreshed.ts_event.replace(tzinfo=UTC)).total_seconds() < 3
    assert (await cache.get_mark(INSTRUMENT))["mark_price"] == "103555.125"
    async with manager.session() as session:
        count = await session.scalar(select(func.count()).select_from(MarkPrice))
    assert count == int(has_history) + int(persist_live)
    assert "live_mark_background_refreshed" in caplog.text


async def test_failed_refresh_preserves_history_and_next_attempt_recovers(
    quote_runtime,
    monkeypatch,
    caplog,
):
    manager, _cache, tasks = quote_runtime
    async with manager.writer_session() as session:
        session.add(
            MarkPrice(
                instrument_id=INSTRUMENT,
                mark_price=Decimal("83024.6"),
                source="fixture:historical",
                ts_event=datetime.now(UTC) - timedelta(days=6),
            )
        )
    failing = True

    async def fetch_contract(self, settle, symbol):
        if failing:
            raise RuntimeError("fixture upstream unavailable")
        return {"mark_price": Decimal("103555.125")}

    monkeypatch.setattr(GateIOPublicClient, "get_futures_contract", fetch_contract)
    initial = await read_quote(manager, persist_live=False)
    await asyncio.wait_for(tasks.started[-1], timeout=3)
    retained = await read_quote(manager, persist_live=False)
    assert retained.mark_price == initial.mark_price
    assert retained.ts_event == initial.ts_event
    assert retained.source == initial.source
    assert "live_mark_background_refresh_failed" in caplog.text
    failing = False
    market_prices._live_mark_refresh_next_allowed[INSTRUMENT] = 0
    await read_quote(manager, persist_live=False)
    await asyncio.wait_for(tasks.started[-1], timeout=3)
    recovered = await read_quote(manager, persist_live=False)
    assert recovered.mark_price == Decimal("103555.125")
