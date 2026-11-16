"""A missing alert snapshot schedules work without doing it inside the GET."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select
from test_writer_api_boundary import owned_api as owned_api

from app.core.config import settings
from app.db.models.market import ComputedDatasetCache
from app.repositories.market_repository import MarketRepository
from app.services.alerts_bundle import AlertsBundleService
from app.services.computed_dataset_cache import (
    _INDICATOR_SERIES_CACHE,
    ComputedDatasetCacheService,
)
from app.services.indicator_matrix import IndicatorMatrixService
from app.services.page_snapshot_cache import alerts_bundle_cache_key
from app.services.precompute import precompute_service


@pytest.mark.asyncio
async def test_missing_alert_read_enqueues_without_sync_refresh(owned_api, monkeypatch):
    _, app = owned_api
    sync_refresh = AsyncMock(side_effect=AssertionError("read attempted synchronous build"))
    enqueue = AsyncMock(
        return_value=SimpleNamespace(accepted=1, deduped=0, queued_keys=["alerts:test"])
    )
    monkeypatch.setattr(AlertsBundleService, "refresh_bundle", sync_refresh)
    monkeypatch.setattr(precompute_service, "enqueue_hint", enqueue)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/alerts/bundle?instrument_id=btc-usdt-perp&timeframe=1h"
        )
    assert response.status_code == 200
    body = response.json()
    assert body["cache_state"] == "missing"
    assert body["refresh_enqueued"] and body["refresh_task_key"] == "alerts:test"
    assert not body["final_decision"]
    sync_refresh.assert_not_awaited()
    enqueue.assert_awaited_once()


@pytest.mark.asyncio
async def test_alert_refresh_returns_published_snapshot_and_queues(owned_api, monkeypatch):
    manager, app = owned_api
    now = datetime.now(UTC)
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=alerts_bundle_cache_key("btc-usdt-perp", "1h"),
            page_type="alerts",
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            payload_json={"final_decision": {"marker": "published"}},
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            source_updated_at=now,
            expires_at=now + timedelta(hours=1),
        )
    sync_refresh = AsyncMock(side_effect=AssertionError("request attempted synchronous build"))
    enqueue = AsyncMock(
        return_value=SimpleNamespace(accepted=1, deduped=0, queued_keys=["alerts:test"])
    )
    monkeypatch.setattr(AlertsBundleService, "refresh_bundle", sync_refresh)
    monkeypatch.setattr(precompute_service, "enqueue_hint", enqueue)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/alerts/refresh?instrument_id=btc-usdt-perp&timeframe=1h"
        )
    assert response.status_code == 200
    body = response.json()
    assert body["final_decision"]["marker"] == "published"
    assert body["refresh_enqueued"] and body["refresh_task_key"] == "alerts:test"
    sync_refresh.assert_not_awaited()
    enqueue.assert_awaited_once()


@pytest.mark.asyncio
async def test_divergence_get_does_not_persist_derived_caches(owned_api):
    manager, app = owned_api
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/alerts/divergence?instrument_id=btc-usdt-perp&timeframe=1h"
        )
    assert response.status_code == 200
    async with manager.session() as session:
        count = await session.scalar(select(func.count()).select_from(ComputedDatasetCache))
    assert count == 0
    # A prior transient read must not suppress the later writer's publication.
    async with manager.writer_session() as session:
        await IndicatorMatrixService(MarketRepository(session)).get_matrix(
            instrument_id="btc-usdt-perp", timeframe="1h", limit=220
        )
    async with manager.session() as session:
        count = await session.scalar(select(func.count()).select_from(ComputedDatasetCache))
    assert count == 3


@pytest.mark.asyncio
async def test_transient_read_ignores_uncommitted_process_cache(owned_api):
    manager, _ = owned_api
    memory_key = None
    try:
        async with manager.writer_session() as writer:
            pending = await ComputedDatasetCacheService(
                MarketRepository(writer)
            ).get_or_build_indicator_series(
                instrument_id="btc-usdt-perp", timeframe="1h", candles=[], indicator_group="core"
            )
            memory_key = f"{settings.database_url}|{pending['_cache']['cache_key']}"
            assert memory_key not in _INDICATOR_SERIES_CACHE
            _INDICATOR_SERIES_CACHE[memory_key] = {"uncommitted_marker": True}
            async with manager.session() as reader:
                visible = await ComputedDatasetCacheService(
                    MarketRepository(reader)
                ).get_or_build_indicator_series(
                    instrument_id="btc-usdt-perp",
                    timeframe="1h",
                    candles=[],
                    indicator_group="core",
                    persist_cache=False,
                )
            assert "uncommitted_marker" not in visible
        assert "uncommitted_marker" not in _INDICATOR_SERIES_CACHE[memory_key]
    finally:
        if memory_key:
            _INDICATOR_SERIES_CACHE.pop(memory_key, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("nested", [False, True])
async def test_rolled_back_indicator_cache_is_never_published_to_memory(owned_api, nested):
    manager, _ = owned_api
    memory_key = None

    async def build(writer):
        nonlocal memory_key
        result = await ComputedDatasetCacheService(
            MarketRepository(writer)
        ).get_or_build_indicator_series(
            instrument_id="btc-usdt-perp", timeframe="1h", candles=[], indicator_group="core"
        )
        memory_key = f"{settings.database_url}|{result['_cache']['cache_key']}"
        assert memory_key not in _INDICATOR_SERIES_CACHE
        raise RuntimeError("roll back the isolated transaction")

    if nested:
        async with manager.writer_session() as writer:
            with pytest.raises(RuntimeError):
                async with writer.begin_nested():
                    await build(writer)
    else:
        with pytest.raises(RuntimeError):
            async with manager.writer_session() as writer:
                await build(writer)
    assert memory_key not in _INDICATOR_SERIES_CACHE
    async with manager.session() as reader:
        assert await reader.scalar(select(func.count()).select_from(ComputedDatasetCache)) == 0


@pytest.mark.asyncio
async def test_indicator_cache_waits_for_outer_commit_after_savepoint(owned_api):
    manager, _ = owned_api
    memory_key = None
    try:
        async with manager.writer_session() as writer:
            async with writer.begin_nested():
                result = await ComputedDatasetCacheService(
                    MarketRepository(writer)
                ).get_or_build_indicator_series(
                    instrument_id="btc-usdt-perp",
                    timeframe="1h",
                    candles=[],
                    indicator_group="core",
                )
                memory_key = f"{settings.database_url}|{result['_cache']['cache_key']}"
                assert memory_key not in _INDICATOR_SERIES_CACHE
            assert memory_key not in _INDICATOR_SERIES_CACHE
        assert memory_key in _INDICATOR_SERIES_CACHE
    finally:
        if memory_key:
            _INDICATOR_SERIES_CACHE.pop(memory_key, None)
