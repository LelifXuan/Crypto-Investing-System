"""Alert acquisition must not hold SQLite's single writer while awaiting a source."""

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
from app.services.market_data_bundle import market_bundle_cache_key
from app.services.page_snapshot_cache import alerts_bundle_cache_key
from app.services.precompute import PrecomputeService
from app.workers import precompute_worker as module


@pytest.mark.asyncio
async def test_alert_provider_wait_does_not_hold_global_writer(precompute_db, monkeypatch):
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
            current_page="alerts",
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            candidates=["alerts"],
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
                    cache_key="alerts-independent-write",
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
async def test_alert_worker_publishes_and_preserves_snapshot_on_source_failure(
    precompute_db, monkeypatch, caplog
):
    await shared_query_cache.clear()
    monkeypatch.setattr(settings, "precompute_enabled", True)
    caplog.set_level(logging.INFO, logger=module.__name__)
    now = datetime.now(UTC)
    end = datetime.fromtimestamp(int(now.timestamp()) // 3600 * 3600, tz=UTC)
    rows = [
        GateMarketCandle(
            ts_open=end - timedelta(hours=240 - index),
            open=Decimal("100") + index,
            high=Decimal("102") + index,
            low=Decimal("99") + index,
            close=Decimal("101") + index,
            volume=Decimal("10"),
            source="fixture:gate-candles",
        )
        for index in range(240)
    ]
    failed = False
    async with db_manager.writer_session() as session:
        await MarketRepository(session).upsert_candles(
            [
                MarketCandle(
                    instrument_id="btc-usdt-perp",
                    timeframe="1h",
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
                    timeframe="1h",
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

    async def provider(*_args, **_kwargs):
        if failed:
            raise httpx.ConnectError("source unavailable")
        return rows

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    worker = module.PrecomputeWorker()
    request = PrecomputeHintRequest(
        current_page="alerts",
        instrument_id="btc-usdt-perp",
        timeframe="1h",
        candidates=["alerts"],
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
        key = alerts_bundle_cache_key("btc-usdt-perp", "1h")
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            row = await repository.get_page_snapshot_cache(key)
            assert row and row.status == "ready" and row.payload_json["divergence_summary"]
            published = row.payload_json
            assert len(await repository.list_candles("btc-usdt-perp", "1h", limit=300)) == 241
            market_cache = await repository.get_computed_dataset_cache(
                market_bundle_cache_key("btc-usdt-perp", "1h", 220)
            )
            assert market_cache and len(market_cache.payload_json["candles"]) == 220
            assert {item["source"] for item in market_cache.payload_json["candles"]} == {
                "fixture:gate-candles"
            }
            assert Decimal(market_cache.payload_json["candles"][-1]["close"]) == rows[-1].close
        assert any(
            "alerts precompute published" in record.getMessage() for record in caplog.records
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
            row = await MarketRepository(session).get_page_snapshot_cache(key)
            assert row.status == "ready" and row.payload_json == published
    finally:
        await shared_query_cache.clear()


@pytest.mark.asyncio
async def test_alert_mapping_change_rejects_new_data_and_preserves_previous_snapshot(
    precompute_db, monkeypatch
):
    await shared_query_cache.clear()
    jobs = PrecomputeService()
    monkeypatch.setattr(jobs, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(module, "precompute_service", jobs)
    started, release = asyncio.Event(), asyncio.Event()
    key = alerts_bundle_cache_key("btc-usdt-perp", "1h")
    old = {"marker": "previous-alert-publication"}
    async with db_manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="alerts",
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            status="ready",
            cache_state="fresh",
            payload_json=old,
        )

    async def provider(*_args, **_kwargs):
        started.set()
        await release.wait()
        return [
            GateMarketCandle(
                ts_open=datetime(2024, 1, 1, tzinfo=UTC),
                open=Decimal("100"),
                high=Decimal("102"),
                low=Decimal("99"),
                close=Decimal("101"),
                volume=Decimal("10"),
                source="fixture:gate-candles",
            )
        ]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    receipt = await jobs.enqueue_hint(
        PrecomputeHintRequest(
            current_page="alerts",
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            candidates=["alerts"],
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
            assert not await repository.list_candles("btc-usdt-perp", "1h")
    finally:
        release.set()
        if not running.done():
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running
        await shared_query_cache.clear()
