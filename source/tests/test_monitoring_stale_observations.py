"""Retain old monitoring evidence without treating it as current direction."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from test_monitoring_dashboard_refresh import _fresh_cache, _monitoring_key, _Repo, _stale_cache

from app.services.monitoring_dashboard import MonitoringDashboardService


def observation(key, timestamp, value):
    return {
        "observation_id": f"example:{key}",
        "indicator_key": key,
        "category": "technical",
        "instrument_id": "btc-usdt-perp",
        "timeframe": "1d",
        "observation_ts": timestamp,
        "value_num": value,
        "value_json": {},
        "signal_state": "bullish",
        "source_provider": "test",
        "is_preliminary": False,
        "quality_score": 95,
    }


def prepared_service(payload, monkeypatch, *, stale):
    cache = _stale_cache(payload) if stale else _fresh_cache(payload)
    repo = _Repo({_monitoring_key(): cache})
    service = MonitoringDashboardService(repo)
    monkeypatch.setattr(
        service, "_enqueue_refresh_hint", AsyncMock(return_value=(True, "monitoring:test"))
    )
    monkeypatch.setattr(
        service, "_enqueue_structure_refresh", AsyncMock(return_value=(False, None))
    )
    captured = []

    def summary(macro, technical, **kwargs):
        captured.append(technical)
        return {}

    monkeypatch.setattr(service, "_terminal_summary_payload", summary)
    return service, repo, captured


@pytest.mark.asyncio
async def test_stale_observations_remain_visible_without_driving_summary(monkeypatch):
    old = observation("rsi_14", "2020-01-01T00:00:00Z", "58")
    service, repo, captured = prepared_service(
        {"technical_observations": [old]}, monkeypatch, stale=True
    )
    result = await service.get_bundle("btc-usdt-perp", "1d", allow_refresh=True)
    assert result.cache_state == "stale" and result.refresh_enqueued
    assert result.technical_indicator_count == 1
    item = result.technical_observations[0]
    assert str(item.value_num) == "58"
    assert item.indicator_judgement["freshness"] == "stale"
    assert item.indicator_judgement["direction"] == "NONE"
    assert item.indicator_judgement["action_effect"] == "OBSERVE"
    assert captured == [[]]
    assert not repo.writes


@pytest.mark.asyncio
async def test_mixed_freshness_preserves_values_and_refreshes_partial_input(monkeypatch):
    old = observation("rsi_14", "2020-01-01T00:00:00Z", "58")
    current = observation("ema_20", datetime.now(UTC).isoformat(), "100")
    service, repo, captured = prepared_service(
        {"technical_observations": [old, current]}, monkeypatch, stale=False
    )
    result = await service.get_bundle("btc-usdt-perp", "1d", allow_refresh=True)
    assert result.cache_state == "stale" and result.refresh_enqueued
    assert result.technical_indicator_count == 2
    assert [item.indicator_judgement["freshness"] for item in result.technical_observations] == [
        "stale",
        "current",
    ]
    assert [item["indicator_key"] for item in captured[0]] == ["ema_20"]
    assert not repo.writes


@pytest.mark.asyncio
async def test_validated_cache_distinguishes_changed_values_at_same_timestamp(monkeypatch):
    old = observation("rsi_14", "2020-01-01T00:00:00Z", "58")
    service, repo, _ = prepared_service({"technical_observations": [old]}, monkeypatch, stale=True)
    first = await service.get_bundle("btc-usdt-perp", "1d", allow_refresh=True)
    repo.snapshots[_monitoring_key()].payload_json["technical_observations"][0]["value_num"] = "59"
    second = await service.get_bundle("btc-usdt-perp", "1d", allow_refresh=True)
    assert str(first.technical_observations[0].value_num) == "58"
    assert str(second.technical_observations[0].value_num) == "59"


@pytest.mark.asyncio
async def test_stale_snapshot_is_delivered_through_sqlite_and_http(tmp_path, monkeypatch):
    from app.api import dependencies
    from app.api.dependencies import CurrentUser, get_current_user
    from app.core.config import settings
    from app.core.db import DatabaseManager
    from app.main import create_app
    from app.repositories.market_repository import MarketRepository
    from app.schemas.market import PrecomputeHintResponse
    from app.services.precompute import precompute_service

    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'monitor.db'}")
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    monkeypatch.setattr(dependencies, "db_manager", manager)
    monkeypatch.setattr(
        precompute_service,
        "enqueue_hint",
        AsyncMock(
            return_value=PrecomputeHintResponse(
                status="queued", accepted=1, queued=1, queued_keys=["monitoring:test"]
            )
        ),
    )
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="t", username="test", roles=["viewer"], is_active=True
    )
    now = datetime.now(UTC)
    try:
        async with manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key=_monitoring_key(),
                page_type="monitoring",
                instrument_id="btc-usdt-perp",
                timeframe="1d",
                payload_json={
                    "technical_observations": [observation("rsi_14", "2020-01-01T00:00:00Z", "58")]
                },
                status="ready",
                cache_state="stale",
                snapshot_at=now - timedelta(days=3),
                data_ts=now - timedelta(days=3),
                source_updated_at=now - timedelta(days=3),
                expires_at=now - timedelta(days=2),
                source_version="test",
            )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/api/v1/monitoring/dashboard")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["cache_state"] == "stale" and body["refresh_enqueued"] is True
        assert body["technical_indicator_count"] == 1
        item = body["technical_observations"][0]
        assert item["value_num"] == "58"
        assert item["indicator_judgement"]["freshness"] == "stale"
        assert item["indicator_judgement"]["direction"] == "NONE"
    finally:
        await manager.disconnect()
