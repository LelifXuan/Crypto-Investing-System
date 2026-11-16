"""Tests for the strategy-unified read-path's degraded-cache handling.

2026-07-25: When the page_snapshot_cache row says cache_state='fresh' but
the cached payload itself is status='degraded' (cache row was written
during a cold prewarm, or older rebuild races), the read-path must
NOT return that stale-degraded content as if it were ready. The
frontend relies on a clean handoff: either get a fully-populated payload
(no banner), or get a degraded payload with refresh_limitations so the
banner can explain that data is being rebuilt.

This file pins that contract: a fresh-by-row-state, degraded-by-content
cache row must be demoted to "stale" on read and fall through to the
cold-read payload that enqueues a rebuild.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session, get_db_writer_session
from app.main import create_app
from app.schemas.refresh import RefreshReceipt
from app.services.strategy_signal.rule_version import UNIFIED_MODEL_VERSION


async def _dummy_db_session():
    yield object()


def _stub_snapshot(*, cache_state: str, payload_status: str):
    """Build a PageSnapshotCache-shaped stub. Tests only need what the
    read-path uses: cache_key/expires_at/payload_json/cache_state/status.
    """
    now = datetime.now(UTC)
    return SimpleNamespace(
        cache_key="strategy_unified:btc-usdt-perp:v3",
        page_type="strategy_unified",
        instrument_id="btc-usdt-perp",
        timeframe=None,
        payload_json={
            "instrument_id": "btc-usdt-perp",
            "model_version": UNIFIED_MODEL_VERSION,
            "status": payload_status,
            "degraded": payload_status == "degraded",
            "degraded_components": ["strategy_unified_cache_missing"],
            "refresh_state": "cache_only",
            "refresh_limitations": [
                "force=true requested six-timeframe strategy refresh before synthesis."
            ],
            "prewarm_status": "idle",
            "unified_state": {
                "code": "DATA_DEGRADED",
                "label": "数据质量不足",
                "permission": "observe",
                "risk_level": "high",
                "current_price": None,
            },
            "horizon_views": {},
            "horizon_governance": {},
            "market_operation": {"chain": {}, "summary": ""},
            "timeframe_stack": [
                {"timeframe": tf, "current_price": "100", "raw_status": {"cache_state": "fresh"}}
                for tf in ("1M", "1w", "1d", "4h", "1h", "15m")
            ],
            "trade_decision": {},
            "opportunity_decisions": {
                tf: {"trade_timeframe": tf, "status": "NO_DIRECTION", "side": "NONE"}
                for tf in ("1w", "1d", "4h")
            },
            "evidence_trace": [],
            "narrative": {},
        },
        status="ready",
        cache_state=cache_state,
        snapshot_at=now,
        expires_at=now + timedelta(hours=1),
        data_ts=now,
    )


def test_stale_degraded_cache_row_is_demoted_and_does_not_serve_content(monkeypatch) -> None:
    """Cache row: cache_state='fresh' + payload.status='degraded' must NOT
    be served as ready content. Endpoint must fall through to the cold-read
    branch (which enqueues a tracked rebuild job, E9) and return payload with
    refresh_limitations appropriate for the cold-read path — distinct from
    whatever text was baked into the cached payload."""
    enqueue_calls: list[tuple[str, str]] = []
    build_calls: list[tuple[str, bool]] = []

    async def fake_build(self, instrument_id="btc-usdt-perp", *, force=False):
        build_calls.append((instrument_id, force))
        return _stub_snapshot(cache_state="fresh", payload_status="ready").payload_json

    def fake_enqueue(instrument_id: str, *, reason: str):  # noqa: ANN001
        enqueue_calls.append((instrument_id, reason))
        return RefreshReceipt(
            job_id="job-e9-cold-degraded",
            scope="strategy_unified",
            status="queued",
            created_at=datetime.now(UTC),
        )

    async def fake_get_snapshot(self, cache_key):
        return _stub_snapshot(cache_state="fresh", payload_status="degraded")

    async def fail_upsert_snapshot(self, **kwargs):
        # The cold-read path on /strategy/unified must NOT write to the
        # page_snapshot_cache (only the rebuild job publishes).
        raise AssertionError("cold-read path must not write page_snapshot_cache; only rebuild does")

    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.get_page_snapshot_cache",
        fake_get_snapshot,
    )
    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.upsert_page_snapshot_cache",
        fail_upsert_snapshot,
    )
    monkeypatch.setattr(
        "app.services.strategy_unified.unified_service.UnifiedStrategyService.build_unified_strategy",
        fake_build,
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

    # The cold-read path enqueues a tracked rebuild (E9, AGENTS §九.2).
    assert enqueue_calls, "cold-read fallback must enqueue a tracked rebuild job"
    assert enqueue_calls[0][1] == "strategy_unified_cold_read"

    # The cold-read path must NOT synchronously build (the rebuild is a job).
    assert build_calls == [], "cold-read fallback must not call build_unified_strategy"

    # The returned payload must NOT be the cached "force=true requested..." text.
    refresh_limitations = payload.get("refresh_limitations") or []
    assert any("后台重建任务已排队" in txt for txt in refresh_limitations), (
        "expected cold-read refresh_limitations to mention the tracked rebuild; "
        f"got {refresh_limitations!r}"
    )

    # The cached stale-degraded payload's refresh_limitations text must not leak.
    assert not any("force=true requested" in txt for txt in refresh_limitations), (
        f"stale-degraded cached refresh_limitations must not leak into the response; "
        f"got {refresh_limitations!r}"
    )

    # The cold-read payload's status is "degraded" but it carries
    # refresh_state="missing" + prewarm_status="enqueued" + the job receipt —
    # the signals the frontend banner needs to display the meaningful state.
    assert payload["status"] == "degraded"
    assert payload["refresh_state"] == "missing"
    assert payload["prewarm_status"] == "enqueued"
    assert payload["refresh_job"]["job_id"] == "job-e9-cold-degraded"


def test_fresh_ready_cache_row_is_served_as_is(monkeypatch) -> None:
    """Regression guard: cache_state='fresh' + payload.status='ready' must
    still be returned by the read-path without falling through to the cold
    branch. We must not over-eagerly demote genuinely fresh content."""

    def fail_enqueue(instrument_id: str, *, reason: str):  # noqa: ANN001, ARG001
        raise AssertionError("fresh+ready cache must not enqueue a rebuild job")

    async def fake_get_snapshot(self, cache_key):
        return _stub_snapshot(cache_state="fresh", payload_status="ready")

    async def fail_build(self, instrument_id="btc-usdt-perp", *, force=False):
        raise AssertionError("fresh+ready cache must not call build_unified_strategy")

    async def fake_guard_cached(repository, instrument_id, payload):
        return payload, False

    monkeypatch.setattr(
        "app.repositories.market_repository.MarketRepository.get_page_snapshot_cache",
        fake_get_snapshot,
    )
    monkeypatch.setattr(
        "app.services.strategy_unified.unified_service.UnifiedStrategyService.build_unified_strategy",
        fail_build,
    )
    monkeypatch.setattr(
        "app.api.v1.endpoints.strategy._guard_cached_strategy",
        fake_guard_cached,
    )
    monkeypatch.setattr(
        "app.api.v1.endpoints.strategy.enqueue_unified_rebuild",
        fail_enqueue,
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
    assert payload["status"] == "ready"
    # prewarm_status pinned to "ready" because the row state is fresh
    assert payload["prewarm_status"] == "ready"
