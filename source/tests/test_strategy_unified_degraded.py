from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session, get_db_writer_session
from app.main import create_app
from app.schemas.market import PrecomputeHintResponse
from app.schemas.refresh import RefreshReceipt


async def _dummy_db_session():
    yield object()


def _canned_enqueue(instrument_id: str, *, reason: str):  # noqa: ANN001
    return RefreshReceipt(
        job_id="job-e9-degraded",
        scope="strategy_unified",
        status="queued",
        created_at=datetime.now(UTC),
    )


def test_strategy_unified_endpoint_returns_200_when_service_throws(monkeypatch) -> None:
    """2026-10-11 (E9): even with UnifiedStrategyService broken, the forced
    read must return HTTP 200 with a degraded shell + refresh-job receipt.
    The service failure now happens inside the background job (see
    test_strategy_unified_refresh_job.py) — it must not surface as a 500,
    and the request path must not attempt a synchronous build."""

    async def _raise(self, instrument_id: str = "btc-usdt-perp", *, force: bool = False):
        raise AssertionError("request path must not build; the tracked job does")

    monkeypatch.setattr(
        "app.services.strategy_unified.unified_service.UnifiedStrategyService.build_unified_strategy",
        _raise,
    )
    monkeypatch.setattr(
        "app.api.v1.endpoints.strategy.enqueue_unified_rebuild",
        _canned_enqueue,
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
    body = response.json()
    assert body["degraded"] is True
    assert body["status"] == "degraded"
    assert body["prewarm_status"] == "enqueued"
    # The shell carries the tracked-job receipt: the failure/progress is
    # observable through /refresh-jobs/{job_id}, never a silent blank.
    assert body["refresh_job"]["job_id"] == "job-e9-degraded"
    assert body["refresh_job"]["scope"] == "strategy_unified"
    # Ensure a placeholder unified_state so frontend can render skeleton
    assert body["unified_state"]["code"] == "SYSTEM_UNAVAILABLE"
    assert body["unified_state"]["permission"] is None
    assert body["unified_state"]["risk_level"] is None


def test_strategy_prewarm_endpoint_enqueues_hint() -> None:
    """POST /strategy/prewarm enqueues a hint and returns immediately."""
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    app.dependency_overrides[get_db_writer_session] = _dummy_db_session
    with (
        patch("app.api.v1.endpoints.strategy.precompute_service") as mock_pc,
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        mock_pc.enqueue_hint = AsyncMock(
            return_value=PrecomputeHintResponse(status="accepted", accepted=1, queued=1)
        )
        response = client.post(
            "/api/v1/strategy/prewarm",
            params={"instrument_id": "btc-usdt-perp"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "accepted"
    assert "eta_seconds" in body

    mock_pc.enqueue_hint.assert_called_once()
    call_arg = mock_pc.enqueue_hint.call_args[0][0]
    assert call_arg.current_page == "strategy"
    assert call_arg.reason == "strategy_cold_start"
    assert "strategy_unified" in call_arg.candidates
    assert "monitoring" in call_arg.candidates
    assert "btc_derivatives" in call_arg.candidates
    assert "macro" in call_arg.candidates
