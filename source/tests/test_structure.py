from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.main import create_app
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintResponse
from app.services.market import MarketService
from app.services.precompute import precompute_service
from app.services.structure import (
    ScoreBundle,
    ScoringConfig,
    StructureFusionEngine,
    StructureSnapshotService,
)
from app.services.structure.events import build_fused_events


@pytest.fixture()
async def structure_db(tmp_path: Path, monkeypatch):
    # Structure tests use this exact synthetic history. A live refresh used to
    # replace it when Gate was reachable, hiding invalid OHLC in the fixture
    # and making fusion assertions depend on network availability.
    async def fixture_refresh(service, *, instrument_id, timeframe, limit, **_kwargs):
        return await service.repository.list_candles(
            instrument_id=instrument_id, timeframe=timeframe, limit=limit
        )

    monkeypatch.setattr(MarketService, "sync_candles_from_provider", fixture_refresh)
    db_path = tmp_path / "structure.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    await db_manager.disconnect()
    await db_manager.connect()
    await db_manager.create_schema()
    async with db_manager.session() as session:
        session.add(
            Instrument(
                instrument_id="btc-usdt-perp",
                venue="GATEIO",
                symbol="BTC_USDT",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("1"),
                margin_model="ISOLATED",
                metadata_json={
                    "gateio": {"product_type": "futures", "contract": "BTC_USDT", "settle": "usdt"}
                },
            )
        )
        start = datetime(2026, 1, 1, tzinfo=UTC)
        base = Decimal("100")
        candles: list[MarketCandle] = []
        for idx in range(80):
            # A regime assertion needs repeated confirmed highs and lows. A
            # monotonic ramp legitimately has insufficient swing evidence.
            cycle = (0, 4, 8, 12, 16, 20, 16, 12, 8, 4, 0, -4)
            open_price = base + Decimal(idx) * Decimal("1.5") + Decimal(cycle[idx % 12])
            high = open_price + Decimal("3.5")
            low = open_price - Decimal("2.5")
            close = open_price + (Decimal("1.8") if idx % 5 else Decimal("-0.6"))
            high = max(high, open_price, close)
            low = min(low, open_price, close)
            candles.append(
                MarketCandle(
                    instrument_id="btc-usdt-perp",
                    timeframe="1h",
                    ts_open=start + timedelta(hours=idx),
                    open=open_price,
                    high=high,
                    low=low,
                    close=close,
                    volume=Decimal("1000") + Decimal(idx * 15),
                    source="test",
                )
            )
        session.add_all(candles)
    try:
        yield
    finally:
        await db_manager.disconnect()


@pytest.mark.asyncio
async def test_structure_service_builds_snapshot(structure_db) -> None:
    async with db_manager.session() as session:
        service = StructureSnapshotService(MarketRepository(session))
        snapshot = await service.refresh_snapshot(
            "btc-usdt-perp", "1h", include_geometry=True, include_diagnostics=True
        )
        events = await service.list_events("btc-usdt-perp", "1h", limit=20)
        alerts = await service.list_alerts("btc-usdt-perp", "1h", limit=20)

    assert snapshot.instrument_id == "btc-usdt-perp"
    assert snapshot.timeframe == "1h"
    assert len(snapshot.systems) == 3
    assert snapshot.overall.overall_bias in {
        "bullish",
        "weak_bullish",
        "bearish",
        "weak_bearish",
        "neutral",
        "uncertain",
        "no_clear_structure",
    }
    assert snapshot.overall.regime in {"trend", "balance", "transition"}
    swing = next(item for item in snapshot.systems if item.system == "swing")
    assert swing.metadata["availability"] == "ready"
    assert snapshot.overall.weight_template in {"trend", "balance", "transition"}
    assert snapshot.overall.weights
    assert snapshot.overall.contribution_breakdown
    assert all(item.effective_score is not None for item in snapshot.systems)
    assert all(item.weight is not None for item in snapshot.systems)
    assert all(item.weighted_contribution is not None for item in snapshot.systems)
    assert snapshot.geometry
    assert snapshot.diagnostics is not None
    assert snapshot.diagnostics.candles_loaded == 80
    assert events
    assert any(item.event_name.startswith("market.structure.") for item in events)
    assert alerts


@pytest.mark.asyncio
async def test_structure_api_endpoints(structure_db) -> None:
    with TestClient(create_app(enable_lifespan=False)) as client:
        refresh_response = client.post(
            "/api/v1/structure/tab/refresh",
            params={"instrument_id": "btc-usdt-perp", "timeframe": "1h"},
        )
        snapshot_response = client.get(
            "/api/v1/structure/tab/snapshot",
            params={
                "instrument_id": "btc-usdt-perp",
                "timeframe": "1h",
                "include_geometry": "true",
                "include_diagnostics": "true",
            },
        )
        events_response = client.get(
            "/api/v1/structure/tab/events",
            params={"instrument_id": "btc-usdt-perp", "timeframe": "1h", "limit": 10},
        )
        alerts_response = client.get(
            "/api/v1/structure/tab/alerts",
            params={"instrument_id": "btc-usdt-perp", "timeframe": "1h", "limit": 10},
        )
        diagnostics_response = client.get(
            "/api/v1/structure/tab/diagnostics",
            params={"instrument_id": "btc-usdt-perp", "timeframe": "1h"},
        )
        bundle_response = client.get(
            "/api/v1/structure/tab/bundle",
            params={
                "instrument_id": "btc-usdt-perp",
                "timeframe": "1h",
                "include_geometry": "true",
                "include_diagnostics": "true",
            },
        )
        page_response = client.get("/structure-page")

    assert refresh_response.status_code == 200
    assert snapshot_response.status_code == 200
    assert events_response.status_code == 200
    assert alerts_response.status_code == 200
    assert diagnostics_response.status_code == 200
    assert bundle_response.status_code == 200
    assert page_response.status_code == 200

    snapshot_payload = snapshot_response.json()
    assert snapshot_payload["timeframe"] == "1h"
    assert len(snapshot_payload["systems"]) == 3
    assert "overall" in snapshot_payload
    assert isinstance(snapshot_payload["active_items"], list)
    assert snapshot_payload["overall"]["regime"] in {"trend", "balance", "transition"}
    assert "weights" in snapshot_payload["overall"]
    assert "contribution_breakdown" in snapshot_payload["overall"]
    assert all("effective_score" in item for item in snapshot_payload["systems"])
    assert all("weight" in item for item in snapshot_payload["systems"])
    assert all("weighted_contribution" in item for item in snapshot_payload["systems"])

    event_payload = events_response.json()
    assert event_payload
    assert event_payload[0]["event_name"].startswith("market.structure.")

    alert_payload = alerts_response.json()
    assert alert_payload
    assert "alert_name" in alert_payload[0]

    diagnostics_payload = diagnostics_response.json()
    assert diagnostics_payload["profile_precision"] == "ohlcv_approx"

    bundle_payload = bundle_response.json()
    assert bundle_payload["snapshot"]["timeframe"] == "1h"
    assert isinstance(bundle_payload["candles"], list)
    assert bundle_payload["candles"]
    assert isinstance(bundle_payload["events"], list)
    assert isinstance(bundle_payload["alerts"], list)
    assert isinstance(bundle_payload["diagnostics"], dict)
    assert "mode" in bundle_payload["snapshot"]["overall"]
    assert "suggested_action" in bundle_payload["snapshot"]["overall"]


def _bundle(
    system: str,
    direction: str,
    score: float,
    *,
    metadata: dict | None = None,
    flags: list[str] | None = None,
) -> ScoreBundle:
    return ScoreBundle(
        system=system,
        direction=direction,
        direction_score=score,
        confidence=0.82,
        quality=0.88,
        freshness=0.92,
        evidence_count=5,
        top_reasons=[f"{system}:{direction}"],
        conflict_flags=flags or [],
        metadata=metadata or {},
    )


def test_structure_fusion_timeframe_conflict_exposes_explanation_fields() -> None:
    engine = StructureFusionEngine(ScoringConfig())
    result = engine.fuse(
        "1h",
        {
            "swing": _bundle("swing", "bullish", 0.18),
            "classic": _bundle("classic", "neutral", 0.02, metadata={"candidate_weight": 0.65}),
            "profile": _bundle("profile", "neutral", 0.01, metadata={"balance_score": 0.45}),
        },
    )

    assert result.conflict_type == "timeframe_conflict"
    assert result.meaning
    assert result.risk
    assert result.need_confirmation
    assert result.invalidation
    assert result.suggested_mode
    assert result.suggested_action


def test_neutral_structure_fusion_builds_event_without_alert_semantics() -> None:
    engine = StructureFusionEngine(ScoringConfig())
    result = engine.fuse(
        "1d",
        {
            "swing": _bundle("swing", "neutral", 0.14),
            "classic": _bundle("classic", "neutral", 0.12),
            "profile": _bundle("profile", "neutral", 0.13),
        },
    )

    assert result.overall_bias == "neutral"
    events = build_fused_events("eth-usdt-perp", "1d", result, datetime.now(UTC))
    assert len(events) == 1
    assert events[0].bias == "neutral"
    assert events[0].event_name == "market.structure.fused.no_clear_structure.confirmed"


def test_structure_fusion_system_and_momentum_conflicts_expose_rich_output() -> None:
    engine = StructureFusionEngine(ScoringConfig())
    result = engine.fuse(
        "4h",
        {
            "swing": _bundle("swing", "bullish", 0.65, flags=["momentum_divergence"]),
            "classic": _bundle("classic", "bearish", -0.58, flags=["momentum_divergence"]),
            "profile": _bundle("profile", "neutral", 0.04),
        },
    )

    assert result.conflict_state is True
    assert result.conflict_type in {"system_conflict", "momentum_divergence"}
    assert result.meaning
    assert result.risk
    assert result.need_confirmation
    assert result.invalidation
    assert result.suggested_mode
    assert result.suggested_action


def test_structure_fusion_volume_and_volatility_conflicts_are_explained() -> None:
    engine = StructureFusionEngine(ScoringConfig())
    volume_conflict = engine.fuse(
        "1d",
        {
            "swing": _bundle("swing", "bullish", 0.50),
            "classic": _bundle("classic", "neutral", 0.02),
            "profile": _bundle("profile", "bearish", -0.40, metadata={"balance_score": 0.72}),
        },
    )
    volatility_conflict = engine.fuse(
        "4h",
        {
            "swing": _bundle("swing", "bullish", 0.32),
            "classic": _bundle("classic", "bullish", 0.20),
            "profile": _bundle("profile", "bearish", -0.28, metadata={"imbalance": 0.55}),
        },
    )

    assert volume_conflict.conflict_type == "volume_conflict"
    assert volume_conflict.meaning and volume_conflict.risk and volume_conflict.suggested_mode
    assert volatility_conflict.conflict_type == "volatility_conflict"
    assert (
        volatility_conflict.meaning
        and volatility_conflict.risk
        and volatility_conflict.need_confirmation
    )


def test_structure_fusion_risk_veto_conflict_blocks_directional_action() -> None:
    engine = StructureFusionEngine(ScoringConfig())
    result = engine.fuse(
        "1d",
        {
            "swing": _bundle("swing", "bullish", 0.48, metadata={"risk_veto": True}),
            "classic": _bundle("classic", "bullish", 0.31),
            "profile": _bundle("profile", "bullish", 0.24),
        },
    )

    assert result.conflict_type == "risk_veto_conflict"
    assert result.risk
    assert result.need_confirmation
    assert result.suggested_mode
    assert result.suggested_action
    assert any(token in result.suggested_action for token in ("暂停", "风险", "观望", "等待"))


@pytest.mark.asyncio
async def test_structure_bundle_contains_mode_confirmation_invalidation_and_action(
    structure_db,
) -> None:
    async with db_manager.session() as session:
        service = StructureSnapshotService(MarketRepository(session))
        await service.refresh_snapshot(
            "btc-usdt-perp", "1h", include_geometry=True, include_diagnostics=True
        )
        bundle = await service.get_bundle(
            "btc-usdt-perp",
            "1h",
            include_geometry=True,
            candles_limit=60,
        )

    assert bundle.snapshot.overall.mode is not None
    assert bundle.snapshot.overall.suggested_action is not None
    assert bundle.snapshot.overall.meaning is not None


@pytest.mark.asyncio
async def test_structure_bundle_returns_missing_cache_state_without_implicit_refresh(
    structure_db,
) -> None:
    async with db_manager.session() as session:
        service = StructureSnapshotService(MarketRepository(session))
        bundle = await service.get_bundle(
            "btc-usdt-perp",
            "1h",
            include_geometry=True,
            candles_limit=60,
        )

    assert bundle.snapshot is None
    assert bundle.cache_state == "missing"
    assert bundle.is_stale is False
    assert bundle.candles
    assert bundle.status_message is not None


@pytest.mark.asyncio
async def test_structure_bundle_reports_stale_snapshot_when_newer_local_candle_exists(
    structure_db,
    monkeypatch,
) -> None:
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        service = StructureSnapshotService(repo)
        snapshot = await service.refresh_snapshot(
            "btc-usdt-perp", "1h", include_geometry=True, include_diagnostics=True
        )
        published = await service.get_bundle("btc-usdt-perp", "1h")
        session.add(
            MarketCandle(
                instrument_id="btc-usdt-perp",
                timeframe="1h",
                ts_open=snapshot.generated_at + timedelta(hours=1),
                open=Decimal("220"),
                high=Decimal("225"),
                low=Decimal("218"),
                close=Decimal("223"),
                volume=Decimal("1500"),
                source="test",
            )
        )
        await session.commit()
        # The next bar only supersedes a closed-bar snapshot after its close;
        # an inserted forming bar must not be treated as completed evidence.
        from app.services.structure import snapshot_service

        class AfterNextClose(datetime):
            @classmethod
            def now(cls, tz=None):
                stamp = snapshot.generated_at + timedelta(hours=2, minutes=5)
                return stamp if tz is None else stamp.astimezone(tz)

        monkeypatch.setattr(snapshot_service, "datetime", AfterNextClose)
        bundle = await service.get_bundle(
            "btc-usdt-perp", "1h", include_geometry=True, candles_limit=100
        )

    assert bundle.snapshot is not None
    assert bundle.cache_state == "stale"
    assert bundle.is_stale is True
    assert bundle.status_message is not None
    assert bundle.last_candle_ts is not None
    assert bundle.freshness_state in {"fresh", "due", "lagging", "stale"}
    # Keep the original window; a newer candle must not shift old geometry.
    assert bundle.candles == published.candles
    assert bundle.candles[-1].ts_open < snapshot.generated_at + timedelta(hours=1)


@pytest.mark.asyncio
async def test_structure_cold_read_never_fetches_or_publishes(structure_db, monkeypatch):
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        service = StructureSnapshotService(repo)
        market_read = AsyncMock(side_effect=AssertionError("read must never fetch a provider"))
        monkeypatch.setattr(service.market_data, "get_bundle", market_read)
        publish = AsyncMock(side_effect=AssertionError("read must never publish a cache"))
        monkeypatch.setattr(repo, "upsert_computed_dataset_cache", publish)
        bundle = await service.get_bundle("btc-usdt-perp", "1h", candles_limit=220)
    assert len(bundle.candles) == 80
    assert bundle.snapshot is None
    market_read.assert_not_awaited()
    publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_structure_rebuild_with_same_candles_has_new_publication_identity(structure_db):
    async with db_manager.session() as session:
        service = StructureSnapshotService(MarketRepository(session))
        candles = await service._load_candles("btc-usdt-perp", "1h", 80)
        first = service._build_bundle_from_candles(
            "btc-usdt-perp", "1h", candles, cache_state="fresh", include_geometry=True
        )
        second = service._build_bundle_from_candles(
            "btc-usdt-perp", "1h", candles, cache_state="fresh", include_geometry=True
        )
    assert first.snapshot.snapshot_version != second.snapshot.snapshot_version
    assert first.candles == second.candles


@pytest.mark.asyncio
async def test_structure_http_read_does_not_wait_for_writer_gate(structure_db, monkeypatch):
    queued = AsyncMock(
        return_value=PrecomputeHintResponse(status="accepted", queued_keys=["structure-test-job"])
    )
    monkeypatch.setattr(precompute_service, "enqueue_hint", queued)
    transport = httpx.ASGITransport(app=create_app(enable_lifespan=False))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Simulate an unrelated background task occupying SQLite's writer gate.
        async with db_manager.writer_session():
            response = await asyncio.wait_for(
                client.get(
                    "/api/v1/structure/tab/bundle",
                    params={"instrument_id": "btc-usdt-perp", "timeframe": "1h"},
                ),
                timeout=2,
            )
    assert response.status_code == 200
    assert len(response.json()["candles"]) == 80
    assert response.json()["refresh_task_key"] == "structure-test-job"
    assert queued.await_args.args[0].candidates == ["structure"]


@pytest.mark.asyncio
async def test_structure_api_accepts_month_cache_timeframe(structure_db) -> None:
    with TestClient(create_app(enable_lifespan=False)) as client:
        response = client.get(
            "/api/v1/structure/tab/bundle",
            params={
                "instrument_id": "btc-usdt-perp",
                "timeframe": "30d",
                "include_geometry": "true",
                "candles_limit": 120,
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert "freshness_state" in payload
    assert payload["cache_state"] in {"missing", "ready", "stale", "fresh"}
