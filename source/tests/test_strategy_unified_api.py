from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session, get_db_writer_session
from app.main import create_app
from app.schemas.refresh import RefreshReceipt


async def _dummy_db_session():
    yield object()


@pytest.mark.asyncio
async def test_cached_strategy_fails_closed_when_live_price_unavailable(monkeypatch) -> None:
    from app.api.v1.endpoints.strategy import _guard_cached_strategy

    async def unavailable(self, instrument_id: str, prefer_live: bool = True, *, persist_live=True):  # noqa: ARG001
        raise RuntimeError("price feed down")

    # 2026-10-11 (E9): the guard moved to the service layer; patch it there.
    monkeypatch.setattr(
        "app.services.strategy_unified.price_guard.MarketService.get_best_mark",
        unavailable,
    )
    payload, invalidated = await _guard_cached_strategy(
        object(),
        "btc-usdt-perp",
        {
            "unified_state": {"permission": "conditional"},
            "trade_decision": {
                "side": "SHORT",
                "permission": "conditional",
                "order_type": "CONDITIONAL_LIMIT",
            },
        },
    )

    assert invalidated is False
    assert payload["trade_decision"]["status"] == "PRICE_UNAVAILABLE"
    assert payload["trade_decision"]["permission"] == "no_trade"
    assert payload["trade_decision"]["levels_active"] is False
    assert payload["recompute_status"] == "enqueued"


@pytest.mark.asyncio
async def test_cached_strategy_rejects_stale_mark_before_level_reconciliation(monkeypatch) -> None:
    from app.api.v1.endpoints.strategy import _guard_cached_strategy

    async def stale(self, instrument_id: str, prefer_live: bool = True, *, persist_live=True):  # noqa: ARG001
        return SimpleNamespace(
            mark_price=Decimal("66382"),
            source="test",
            ts_event=datetime.now(UTC) - timedelta(seconds=61),
        )

    # 2026-10-11 (E9): the guard moved to the service layer; patch it there.
    monkeypatch.setattr(
        "app.services.strategy_unified.price_guard.MarketService.get_best_mark",
        stale,
    )
    payload, invalidated = await _guard_cached_strategy(
        object(),
        "btc-usdt-perp",
        {
            "unified_state": {"permission": "conditional"},
            "trade_decision": {
                "side": "SHORT",
                "invalidation": 65_861.23,
                "lifecycle_state": "SETUP_DETECTED",
            },
        },
    )

    assert invalidated is False
    assert payload["trade_decision"]["status"] == "PRICE_STALE"
    assert payload["trade_decision"]["lifecycle_state"] == "SETUP_DETECTED"


def test_strategy_unified_force_read_returns_receipt_without_sync_build(monkeypatch) -> None:
    """2026-10-11 (E9, AGENTS §九): a forced rebuild must NOT run
    build_unified_strategy (10-18 s) synchronously inside the GET while
    holding a session. The request returns a degraded shell carrying a
    tracked refresh-job receipt; the actual build happens in the job."""
    build_calls: list[tuple[str, bool]] = []

    async def fail_build(self, instrument_id: str = "btc-usdt-perp", *, force: bool = False):
        build_calls.append((instrument_id, force))
        raise AssertionError("force read must not build synchronously in the request path")

    async def fail_upsert_snapshot(self, **kwargs):  # noqa: ARG001
        raise AssertionError("force read must not write the snapshot; the rebuild job does")

    enqueue_calls: list[str] = []

    def fake_enqueue(instrument_id: str, *, reason: str):  # noqa: ANN001
        enqueue_calls.append((instrument_id, reason))
        return RefreshReceipt(
            job_id="job-e9-force",
            scope="strategy_unified",
            status="queued",
            created_at=datetime.now(UTC),
        )

    async def no_cached_snapshot(self, cache_key: str):  # noqa: ARG001
        return None

    monkeypatch.setattr(
        "app.services.strategy_unified.unified_service.UnifiedStrategyService.build_unified_strategy",
        fail_build,
    )
    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.upsert_page_snapshot_cache",
        fail_upsert_snapshot,
    )
    monkeypatch.setattr(
        "app.api.v1.endpoints.strategy.enqueue_unified_rebuild",
        fake_enqueue,
    )
    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.get_page_snapshot_cache",
        no_cached_snapshot,
    )

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    app.dependency_overrides[get_db_writer_session] = _dummy_db_session
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/v1/strategy/unified",
            params={"instrument_id": "btc-usdt-perp", "force": "true"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["refresh_state"] == "requested"
    assert payload["prewarm_status"] == "enqueued"
    assert payload["refresh_job"]["job_id"] == "job-e9-force"
    assert payload["refresh_job"]["scope"] == "strategy_unified"
    assert build_calls == [], "force read must not build synchronously in the request path"
    assert enqueue_calls == [("btc-usdt-perp", "strategy_unified_forced_rebuild")]


def test_strategy_unified_cold_read_returns_shell_without_build(monkeypatch) -> None:
    async def no_cached_snapshot(self, cache_key: str):  # noqa: ARG001
        return None

    async def fail_upsert_snapshot(self, **kwargs):  # noqa: ARG001
        raise AssertionError("cold read should not write a unified snapshot")

    async def fail_build(self, instrument_id: str = "btc-usdt-perp", *, force: bool = False):
        raise AssertionError("cold read should not synchronously build unified strategy")

    enqueue_calls: list[str] = []

    def fake_enqueue(instrument_id: str, *, reason: str):  # noqa: ANN001
        enqueue_calls.append((instrument_id, reason))
        return RefreshReceipt(
            job_id="job-e9-cold",
            scope="strategy_unified",
            status="queued",
            created_at=datetime.now(UTC),
        )

    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.get_page_snapshot_cache",
        no_cached_snapshot,
    )
    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.upsert_page_snapshot_cache",
        fail_upsert_snapshot,
    )
    monkeypatch.setattr(
        "app.services.strategy_unified.unified_service.UnifiedStrategyService.build_unified_strategy",
        fail_build,
    )
    monkeypatch.setattr(
        "app.api.v1.endpoints.strategy.enqueue_unified_rebuild",
        fake_enqueue,
    )

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    app.dependency_overrides[get_db_writer_session] = _dummy_db_session
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/api/v1/strategy/unified",
            params={"instrument_id": "btc-usdt-perp"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["prewarm_status"] == "enqueued"
    assert payload["refresh_state"] == "missing"
    # E9: the cold read is trackable — it carries the targeted rebuild-job
    # receipt instead of a bare precompute hint (AGENTS §九.2).
    assert payload["refresh_job"]["job_id"] == "job-e9-cold"
    assert payload["refresh_job"]["scope"] == "strategy_unified"
    assert enqueue_calls == [("btc-usdt-perp", "strategy_unified_cold_read")]
