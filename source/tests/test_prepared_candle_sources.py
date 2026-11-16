"""Prepared market windows must not silently combine different price sources."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_precompute import precompute_db as precompute_db

from app.cache.shared_query_cache import shared_query_cache
from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import MarketCandle
from app.integrations.gateio import GateIOPublicClient, GateMarketCandle
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.cache_registry import structure_bundle_cache_key
from app.services.market_candle_refresh import CandleRefreshUnavailable, prepare_candle_refresh
from app.services.market_data_bundle import MarketDataBundleService, market_bundle_cache_key
from app.services.page_snapshot_cache import alerts_bundle_cache_key
from app.services.precompute import PrecomputeService
from app.workers import precompute_worker as module


def candle(index: int, source: str) -> MarketCandle:
    return MarketCandle(
        instrument_id="btc-usdt-perp",
        timeframe="4h",
        ts_open=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=4 * index),
        open=Decimal(100 + index),
        high=Decimal(102 + index),
        low=Decimal(99 + index),
        close=Decimal(101 + index),
        volume=Decimal(10),
        source=source,
    )


async def test_short_prepared_window_uses_only_same_source_history(precompute_db):
    original = [candle(index, "feed-a") for index in range(8)]
    other_feed = [candle(index, "feed-b") for index in range(4, 8)]
    async with db_manager.writer_session() as session:
        repository = MarketRepository(session)
        saved = await repository.upsert_candles(original)
        prepared = tuple(saved[-2:])
        await repository.upsert_candles([*other_feed, candle(10, "feed-a")])
        bundle = await MarketDataBundleService(repository).get_bundle(
            "btc-usdt-perp",
            "4h",
            220,
            prepared_candles=prepared,
            persist_cache=False,
        )
        assert len(bundle["candles"]) == 8
        assert {item["source"] for item in bundle["candles"]} == {"feed-a"}
        assert Decimal(bundle["candles"][-1]["close"]) == original[-1].close
        assert not bundle["coverage"]["requested_complete"]


async def test_mixed_prepared_window_is_rejected(precompute_db):
    async with db_manager.session() as session:
        repository = MarketRepository(session)
        with pytest.raises(ValueError, match="prepared_market_candles_scope_mismatch"):
            await MarketDataBundleService(repository).get_bundle(
                "btc-usdt-perp",
                "4h",
                220,
                prepared_candles=(candle(0, "feed-a"), candle(1, "feed-b")),
            )


async def test_mixed_provider_source_is_rejected_before_writing(precompute_db, monkeypatch):
    async def provider(*_args, **_kwargs):
        return [
            GateMarketCandle(
                ts_open=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=4 * index),
                open=Decimal("100"),
                high=Decimal("102"),
                low=Decimal("99"),
                close=Decimal("101"),
                volume=Decimal("10"),
                source=source,
            )
            for index, source in enumerate(("feed-a", "feed-b"))
        ]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    async with db_manager.session() as session:
        repository = MarketRepository(session)
        with pytest.raises(CandleRefreshUnavailable, match="provider_source_mismatch"):
            await prepare_candle_refresh(repository, "btc-usdt-perp", "4h", 220)
        assert not await repository.list_candles("btc-usdt-perp", "4h")


@pytest.mark.parametrize(
    ("page", "timeframe", "hours"), [("alerts", "1h", 1), ("structure", "4h", 4)]
)
async def test_worker_publication_uses_one_source_for_short_response(
    precompute_db, monkeypatch, page, timeframe, hours
):
    await shared_query_cache.clear()
    jobs = PrecomputeService()
    monkeypatch.setattr(jobs, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(module, "precompute_service", jobs)
    interval = timedelta(hours=hours)
    now = datetime.now(UTC)
    end = datetime.fromtimestamp(
        int(now.timestamp()) // int(interval.total_seconds()) * int(interval.total_seconds()), UTC
    )
    source_rows = [
        GateMarketCandle(
            ts_open=end - interval * (60 - index),
            open=Decimal(100 + index),
            high=Decimal(102 + index),
            low=Decimal(99 + index),
            close=Decimal(101 + index),
            volume=Decimal(10),
            source="feed-a",
        )
        for index in range(60)
    ]

    def as_model(row, source):
        return MarketCandle(
            instrument_id="btc-usdt-perp",
            timeframe=timeframe,
            ts_open=row.ts_open,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=row.volume,
            source=source,
        )

    async with db_manager.writer_session() as session:
        await MarketRepository(session).upsert_candles(
            [as_model(row, "feed-a") for row in source_rows[:-2]]
            + [as_model(row, "feed-b") for row in source_rows[-10:]]
        )

    async def provider(*_args, **_kwargs):
        return source_rows[-2:]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    receipt = await jobs.enqueue_hint(
        PrecomputeHintRequest(
            current_page=page,
            instrument_id="btc-usdt-perp",
            timeframe=timeframe,
            candidates=[page],
            reason="test",
            priority=2,
        )
    )
    worker = module.PrecomputeWorker()
    try:
        assert await jobs.process_next(
            None, run_task=worker._run_task, save_failure=worker._save_failure
        )
        assert (await jobs.task_status(receipt.queued_keys[0])).status == "completed"
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            limit = 221 if page == "structure" else 220
            market = await repository.get_computed_dataset_cache(
                market_bundle_cache_key("btc-usdt-perp", timeframe, limit)
            )
            assert market and len(market.payload_json["candles"]) == 60
            assert {item["source"] for item in market.payload_json["candles"]} == {"feed-a"}
            key = (
                structure_bundle_cache_key("btc-usdt-perp", timeframe, True, 220)
                if page == "structure"
                else alerts_bundle_cache_key("btc-usdt-perp", timeframe)
            )
            snapshot = await repository.get_page_snapshot_cache(key)
            assert snapshot and snapshot.status == "ready"
            if page == "structure":
                assert {item["source"] for item in snapshot.payload_json["candles"]} == {"feed-a"}
                assert len(snapshot.payload_json["candles"]) == 60
    finally:
        await shared_query_cache.clear()
