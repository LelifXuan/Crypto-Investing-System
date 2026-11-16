"""The legacy strategy read never rebuilds or invents a cold decision."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from test_strategy_bundle_shape_guard import _good_bundle_row
from test_writer_api_boundary import owned_api as owned_api

from app.core.config import settings
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.cache_registry import strategy_bundle_cache_key
from app.services.precompute import PrecomputeService
from app.services.strategy_signal.service import StrategySignalService


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", [False, True])
async def test_cold_or_invalid_strategy_does_not_synchronously_recompute(
    owned_api, monkeypatch, broken
):
    _, app = owned_api
    now = datetime.now(UTC)
    row = (
        SimpleNamespace(
            cache_state="fresh",
            status="ready",
            payload_json={"decision": {"raw": "not-a-decision"}},
            snapshot_at=now,
            source_updated_at=now,
            data_ts=now,
            expires_at=now + timedelta(hours=1),
            source_version="test",
        )
        if broken
        else None
    )
    monkeypatch.setattr(MarketRepository, "get_page_snapshot_cache", AsyncMock(return_value=row))
    key = strategy_bundle_cache_key("btc-usdt-perp", "1d")
    queued = AsyncMock(return_value={"queued_keys": [key]})
    refresh = AsyncMock(side_effect=AssertionError("read attempted synchronous strategy build"))
    monkeypatch.setattr(StrategySignalService, "enqueue_refresh", queued)
    monkeypatch.setattr(StrategySignalService, "refresh_bundle", refresh)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/strategy/bundle?instrument_id=btc-usdt-perp&timeframe=1d"
        )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == (
        "strategy_published_snapshot_invalid" if broken else "strategy_snapshot_pending"
    )
    refresh.assert_not_awaited()
    queued.assert_awaited()


@pytest.mark.asyncio
async def test_stale_valid_strategy_remains_available_during_refresh(owned_api, monkeypatch):
    _, app = owned_api
    row = _good_bundle_row()
    row.cache_state = "stale"
    row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    monkeypatch.setattr(MarketRepository, "get_page_snapshot_cache", AsyncMock(return_value=row))
    key = strategy_bundle_cache_key("eth-usdt-perp", "4h")
    queued = AsyncMock(return_value={"queued_keys": [key]})
    refresh = AsyncMock(side_effect=AssertionError("read attempted synchronous strategy build"))
    monkeypatch.setattr(StrategySignalService, "enqueue_refresh", queued)
    monkeypatch.setattr(StrategySignalService, "refresh_bundle", refresh)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/strategy/bundle?instrument_id=eth-usdt-perp&timeframe=4h"
        )
    assert response.status_code == 200
    body = response.json()
    assert body["decision"]["strategy_state"] == "SHORT_BIAS"
    assert body["cache_state"] == "stale" and body["refresh_task_key"] == key
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_decision_route_does_not_invent_a_cold_conclusion(owned_api, monkeypatch):
    _, app = owned_api
    monkeypatch.setattr(MarketRepository, "get_page_snapshot_cache", AsyncMock(return_value=None))
    key = strategy_bundle_cache_key("btc-usdt-perp", "1d")
    monkeypatch.setattr(
        StrategySignalService,
        "enqueue_refresh",
        AsyncMock(return_value={"queued_keys": ["unrelated-unified-task", key]}),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/strategy/decision?instrument_id=btc-usdt-perp&timeframe=1d"
        )
    assert response.status_code == 503
    assert response.json()["detail"] == {
        "code": "strategy_snapshot_pending",
        "refresh_task_key": key,
    }


@pytest.mark.asyncio
async def test_invalid_snapshot_requeues_after_completed_task_but_dedupes_active(monkeypatch):
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(settings, "precompute_min_seconds_between_same_key", 60)
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    request = PrecomputeHintRequest(
        current_page="strategy",
        instrument_id="btc-usdt-perp",
        timeframe="1d",
        candidates=["strategy"],
        reason="bundle_shape_guard",
        visible=True,
        priority=1,
    )
    first = await service.enqueue_hint(request)
    duplicate = await service.enqueue_hint(request)
    assert first.accepted == 1 and duplicate.deduped == 1
    assert first.queued_keys == duplicate.queued_keys
    assert await service.process_next(None, run_task=AsyncMock())
    repair = await service.enqueue_hint(request)
    assert repair.accepted == 1 and repair.queued_keys == first.queued_keys
