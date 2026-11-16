"""Structure acquisition must not hold SQLite's writer while awaiting a source."""

import asyncio
import logging
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from test_precompute import precompute_db as precompute_db

from app.cache.shared_query_cache import shared_query_cache
from app.core.config import settings
from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.integrations.gateio import GateIOPublicClient, GateMarketCandle
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.cache_registry import structure_bundle_cache_key
from app.services.precompute import PrecomputeService
from app.workers import precompute_worker as module


@pytest.mark.asyncio
async def test_structure_provider_wait_does_not_hold_global_writer(precompute_db, monkeypatch):
    await shared_query_cache.clear()
    jobs = PrecomputeService()
    monkeypatch.setattr(jobs, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(module, "precompute_service", jobs)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_provider(*_args, **_kwargs):
        started.set()
        await release.wait()
        return []

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", slow_provider)
    await jobs.enqueue_hint(
        PrecomputeHintRequest(
            current_page="market-structure",
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            candidates=["structure"],
            reason="test",
            priority=2,
        )
    )
    worker = module.PrecomputeWorker()
    running = asyncio.create_task(
        jobs.process_next(None, run_task=worker._run_task, save_failure=worker._save_failure)
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=5)

        async def independent_write():
            async with db_manager.writer_session() as session:
                await MarketRepository(session).upsert_page_snapshot_cache(
                    cache_key="structure-independent-write",
                    page_type="test",
                    status="ready",
                    payload_json={"ok": 1},
                )

        await asyncio.wait_for(independent_write(), timeout=3)
    finally:
        release.set()
        if not running.done():
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_structure_worker_publishes_real_inputs_and_keeps_snapshot_on_source_failure(
    precompute_db, monkeypatch, caplog
):
    await shared_query_cache.clear()
    monkeypatch.setattr(settings, "precompute_enabled", True)
    caplog.set_level(logging.INFO, logger=module.__name__)
    now = datetime.now(UTC)
    end = datetime.fromtimestamp(int(now.timestamp()) // 14400 * 14400, tz=UTC)
    rows = [
        GateMarketCandle(
            ts_open=end - timedelta(hours=4 * (240 - index)),
            open=Decimal("100") + index,
            high=Decimal("102") + index,
            low=Decimal("99") + index,
            close=Decimal("101") + index,
            volume=Decimal("10"),
            source="fixture:gate-candles",
        )
        for index in range(240)
    ]
    async with db_manager.writer_session() as session:
        await MarketRepository(session).upsert_candles(
            [
                MarketCandle(
                    instrument_id="btc-usdt-perp",
                    timeframe="4h",
                    ts_open=rows[-1].ts_open,
                    open=Decimal("999"),
                    high=Decimal("1001"),
                    low=Decimal("998"),
                    close=Decimal("1000"),
                    volume=Decimal("10"),
                    source="different-feed",
                ),
                MarketCandle(
                    instrument_id="btc-usdt-perp",
                    timeframe="4h",
                    ts_open=rows[-1].ts_open,
                    open=Decimal("100"),
                    high=Decimal("102"),
                    low=Decimal("99"),
                    close=Decimal("101"),
                    volume=Decimal("10"),
                    source="fixture:gate-candles",
                ),
            ]
        )
    failed = False

    async def provider(*_args, **_kwargs):
        if failed:
            raise httpx.ConnectError("source unavailable")
        return rows

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    worker = module.PrecomputeWorker()
    request = PrecomputeHintRequest(
        current_page="market-structure",
        instrument_id="btc-usdt-perp",
        timeframe="4h",
        candidates=["structure"],
        reason="test",
        priority=2,
    )
    try:
        jobs = PrecomputeService()
        monkeypatch.setattr(jobs, "_cpu_is_idle", lambda: True)
        monkeypatch.setattr(module, "precompute_service", jobs)
        receipt = await jobs.enqueue_hint(request)
        assert await jobs.process_next(
            None, run_task=worker._run_task, save_failure=worker._save_failure
        )
        assert (await jobs.task_status(receipt.queued_keys[0])).status == "completed"
        key = structure_bundle_cache_key("btc-usdt-perp", "4h", True, 220)
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            saved = await repository.get_page_snapshot_cache(key)
            assert saved and saved.status == "ready" and saved.payload_json["snapshot"]
            published = saved.payload_json
            candles = published["candles"]
            assert len(candles) == 220 and {item["source"] for item in candles} == {
                "fixture:gate-candles"
            }
            assert Decimal(candles[-1]["close"]) == rows[-1].close
        assert any(
            "structure precompute completed" in record.getMessage() for record in caplog.records
        )

        failed = True
        retry = PrecomputeService()
        monkeypatch.setattr(retry, "_cpu_is_idle", lambda: True)
        monkeypatch.setattr(module, "precompute_service", retry)
        receipt = await retry.enqueue_hint(request)
        assert not await retry.process_next(
            None, run_task=worker._run_task, save_failure=worker._save_failure
        )
        assert (await retry.task_status(receipt.queued_keys[0])).status == "error"
        async with db_manager.session() as session:
            saved = await MarketRepository(session).get_page_snapshot_cache(key)
            assert saved.status == "ready" and saved.payload_json == published
    finally:
        await shared_query_cache.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["forming", "stale"])
async def test_structure_without_current_closed_bar_keeps_previous_snapshot(
    precompute_db, monkeypatch, kind
):
    await shared_query_cache.clear()
    jobs = PrecomputeService()
    monkeypatch.setattr(jobs, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(module, "precompute_service", jobs)
    key = structure_bundle_cache_key("btc-usdt-perp", "4h", True, 220)
    old = {"marker": "previous-structure-publication"}
    async with db_manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="structure",
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            status="ready",
            cache_state="fresh",
            payload_json=old,
        )
        await MarketRepository(session).upsert_candles(
            [
                MarketCandle(
                    instrument_id="btc-usdt-perp",
                    timeframe="4h",
                    ts_open=datetime(2024, 1, 1, tzinfo=UTC),
                    open=Decimal("100"),
                    high=Decimal("102"),
                    low=Decimal("99"),
                    close=Decimal("101"),
                    volume=Decimal("10"),
                    source="fixture:gate-candles",
                )
            ]
        )
    now = datetime.now(UTC)
    opened = datetime.fromtimestamp(int(now.timestamp()) // 14400 * 14400, tz=UTC)

    async def provider(*_args, **_kwargs):
        return [
            GateMarketCandle(
                ts_open=opened if kind == "forming" else datetime(2024, 1, 2, tzinfo=UTC),
                open=Decimal("100"),
                high=Decimal("102"),
                low=Decimal("99"),
                close=Decimal("101"),
                volume=Decimal("10"),
                source="fixture:gate-candles",
            )
        ]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    request = PrecomputeHintRequest(
        current_page="market-structure",
        instrument_id="btc-usdt-perp",
        timeframe="4h",
        candidates=["structure"],
        reason="test",
        priority=2,
    )
    worker = module.PrecomputeWorker()
    try:
        receipt = await jobs.enqueue_hint(request)
        assert not await jobs.process_next(
            None, run_task=worker._run_task, save_failure=worker._save_failure
        )
        state = await jobs.task_status(receipt.queued_keys[0])
        reason = "closed_candles_unavailable" if kind == "forming" else "closed_candles_stale"
        assert state.status == "error" and reason in state.last_error
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            saved = await repository.get_page_snapshot_cache(key)
            assert saved.status == "ready" and saved.payload_json == old
            retained = await repository.list_candles("btc-usdt-perp", "4h")
            assert len(retained) == 1 and retained[0].ts_open.year == 2024
    finally:
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_structure_mapping_change_preserves_previous_snapshot(precompute_db, monkeypatch):
    await shared_query_cache.clear()
    jobs = PrecomputeService()
    monkeypatch.setattr(jobs, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(module, "precompute_service", jobs)
    started, release = asyncio.Event(), asyncio.Event()
    key = structure_bundle_cache_key("btc-usdt-perp", "4h", True, 220)
    old = {"marker": "previous-structure-publication"}
    async with db_manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="structure",
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            status="ready",
            cache_state="fresh",
            payload_json=old,
        )

    async def provider(*_args, **_kwargs):
        started.set()
        await release.wait()
        now = datetime.now(UTC)
        opened = datetime.fromtimestamp(int(now.timestamp()) // 14400 * 14400 - 14400, tz=UTC)
        return [
            GateMarketCandle(
                ts_open=opened,
                open=Decimal("100"),
                high=Decimal("102"),
                low=Decimal("99"),
                close=Decimal("101"),
                volume=Decimal("10"),
                source="fixture:gate-candles",
            )
        ]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    request = PrecomputeHintRequest(
        current_page="market-structure",
        instrument_id="btc-usdt-perp",
        timeframe="4h",
        candidates=["structure"],
        reason="test",
        priority=2,
    )
    receipt = await jobs.enqueue_hint(request)
    worker = module.PrecomputeWorker()
    running = asyncio.create_task(
        jobs.process_next(None, run_task=worker._run_task, save_failure=worker._save_failure)
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        async with db_manager.writer_session() as session:
            instrument = await session.get(Instrument, "btc-usdt-perp")
            instrument.metadata_json = {
                "gateio": {"product_type": "futures", "contract": "ETH_USDT", "settle": "usdt"}
            }
        release.set()
        assert not await asyncio.wait_for(running, timeout=10)
        state = await jobs.task_status(receipt.queued_keys[0])
        assert state.status == "error" and "instrument_mapping_changed" in state.last_error
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            saved = await repository.get_page_snapshot_cache(key)
            assert saved.status == "ready" and saved.payload_json == old
            assert not await repository.list_candles("btc-usdt-perp", "4h")
    finally:
        release.set()
        if not running.done():
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running
        await shared_query_cache.clear()
