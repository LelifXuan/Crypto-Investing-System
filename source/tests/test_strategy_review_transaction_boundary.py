"""Review refreshes and strategy snapshots respect their transaction boundary."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.api import dependencies
from app.api.dependencies import CurrentUser, get_current_user
from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.market import (
    StrategySignal,
    StrategySignalOutcome,
    StrategySignalReviewObservation,
)
from app.main import create_app
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.schemas.refresh import RefreshReceipt
from app.services.precompute import PrecomputeService, PrecomputeTaskPlanner
from app.services.refresh_jobs import RefreshJobService
from app.services.strategy_signal import review_refresh
from app.services.strategy_signal import service as strategy_service
from app.services.strategy_signal.errors import StrategyInputUnavailable
from app.services.strategy_signal.outcome_engine import StrategyOutcomeEngine
from app.services.strategy_signal.review_engine import ReviewEngine
from app.services.strategy_signal.snapshot_builder import StrategySnapshotBuilder
from app.services.strategy_unified import rebuild_job
from app.services.strategy_unified.data_loader import MarketContextBuilder


@pytest.fixture
async def owned_api(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'review.db').as_posix()}"
    )
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    monkeypatch.setattr(dependencies, "db_manager", manager)
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="t", username="test", roles=["admin"], is_active=True
    )
    try:
        yield manager, app
    finally:
        await manager.disconnect()


@pytest.fixture
async def review_jobs(owned_api, monkeypatch):
    manager, _ = owned_api
    jobs = RefreshJobService()
    monkeypatch.setattr(review_refresh, "db_manager", manager)
    monkeypatch.setattr(review_refresh, "refresh_job_service", jobs)
    monkeypatch.setattr(review_refresh, "_attempts", {})
    monkeypatch.setattr("app.api.v1.endpoints.refresh_jobs.refresh_job_service", jobs)
    try:
        yield jobs
    finally:
        await jobs.shutdown()


def signal(key, kind, when):
    return StrategySignal(
        signal_key=key,
        signal_type=kind,
        instrument_id="btc-usdt-perp",
        timeframe="1h",
        signal_ts=when,
        direction="long",
        signal_state="LONG_TRIGGERED",
    )


def outcome(key, status, when):
    return StrategySignalOutcome(
        signal_key=key,
        signal_type="market_strategy_signal",
        instrument_id="btc-usdt-perp",
        timeframe="1h",
        signal_ts=when,
        direction="long",
        outcome_status=status,
    )


@pytest.mark.asyncio
async def test_review_reads_while_background_refresh_waits_for_writer(owned_api, review_jobs):
    manager, app = owned_api
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        async with manager.writer_session():
            response = await asyncio.wait_for(client.get("/api/v1/strategy/review"), timeout=3)
            repeated = await asyncio.wait_for(client.get("/api/v1/strategy/review"), timeout=3)
            job_id = response.json()["refresh_job"]["job_id"]
            assert repeated.json()["refresh_job"]["job_id"] == job_id
            assert review_jobs.status(job_id).status in {"queued", "running"}
        result = await review_jobs.wait(job_id, timeout_seconds=5)
    assert response.status_code == 200
    assert response.json()["summary"]["tp1_hit_rate"] is None
    assert response.json()["summary"]["sample_status"] == "insufficient_sample"
    assert result.status == "success"


@pytest.mark.asyncio
async def test_missing_review_migration_reports_failed_job_and_preserves_old_data(
    owned_api, review_jobs
):
    manager, app = owned_api
    timestamp = datetime(2024, 1, 1, tzinfo=UTC)
    async with manager.writer_session() as session:
        session.add_all(
            [
                signal("old", "market_strategy_signal", timestamp),
                outcome("old", "tp1_hit", timestamp),
            ]
        )
    async with manager.engine.begin() as connection:
        await connection.run_sync(StrategySignalReviewObservation.__table__.drop)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/strategy/review")
        assert response.status_code == 200
        assert response.json()["latest_records"][0]["outcome_status"] == "unverified"
        assert "数据表缺失或结构不匹配" in " ".join(response.json()["review_warnings"])
        job = await review_jobs.wait(response.json()["refresh_job"]["job_id"], timeout_seconds=5)
        assert job.status == "failed"
        refreshed = await client.get("/api/v1/strategy/review")
        assert "后台更新失败" in " ".join(refreshed.json()["review_warnings"])
    async with manager.session() as session:
        saved = (await session.execute(select(StrategySignalOutcome))).scalar_one()
        assert saved.outcome_status == "tp1_hit"


@pytest.mark.asyncio
async def test_failed_review_refresh_rolls_back_its_partial_write(
    owned_api, review_jobs, monkeypatch
):
    manager, app = owned_api

    async def partial_update(self, **kwargs):
        self.repository.session.add(outcome("partial", "active", datetime.now(UTC)))
        await self.repository.session.flush()
        raise RuntimeError("outcome calculation failed after write")

    monkeypatch.setattr(StrategyOutcomeEngine, "update_signal_outcomes", partial_update)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/strategy/review")
        assert response.status_code == 200
        job_id = response.json()["refresh_job"]["job_id"]
        assert (await review_jobs.wait(job_id, timeout_seconds=5)).status == "failed"
        status = await client.get(f"/api/v1/refresh-jobs/{job_id}")
        assert status.json()["status"] == "failed"
        repeated = await client.get("/api/v1/strategy/review")
        assert repeated.json()["refresh_job"]["job_id"] == job_id
        assert "后台更新失败" in " ".join(repeated.json()["review_warnings"])
    async with manager.writer_session() as session:
        assert await session.scalar(select(func.count()).select_from(StrategySignalOutcome)) == 0


@pytest.mark.asyncio
async def test_review_keeps_published_results_until_refresh_completes(
    owned_api, review_jobs, monkeypatch
):
    manager, app = owned_api
    timestamp = datetime(2024, 1, 1, tzinfo=UTC)
    async with manager.writer_session() as session:
        session.add(signal("example", "market_strategy_signal", timestamp))
    entered, release = asyncio.Event(), asyncio.Event()

    async def refresh(self, **kwargs):
        entered.set()
        await release.wait()
        self.repository.session.add(outcome("example", "tp1_hit", timestamp))
        await self.repository.session.flush()

    monkeypatch.setattr(StrategyOutcomeEngine, "update_signal_outcomes", refresh)
    monkeypatch.setattr(StrategyOutcomeEngine, "is_verified_observation", lambda *args: True)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            first = await client.get("/api/v1/strategy/review")
            assert first.status_code == 200
            assert first.json()["summary"]["pending_signals"] == 1
            job_id = first.json()["refresh_job"]["job_id"]
            await asyncio.wait_for(entered.wait(), timeout=5)
            old = await client.get("/api/v1/strategy/review")
            assert old.json()["summary"]["pending_signals"] == 1
            assert old.json()["refresh_job"]["job_id"] == job_id
            release.set()
            assert (await review_jobs.wait(job_id, timeout_seconds=5)).status == "success"
            updated = await client.get("/api/v1/strategy/review")
            assert updated.json()["summary"]["closed_signals"] == 1
            assert updated.json()["summary"]["tp1_hit_rate"] == 100
            assert updated.json()["refresh_job"]["job_id"] == job_id
    finally:
        release.set()


@pytest.mark.asyncio
async def test_review_does_not_pair_old_read_with_a_newly_completed_receipt(
    owned_api, review_jobs, monkeypatch
):
    manager, app = owned_api
    timestamp = datetime(2024, 1, 1, tzinfo=UTC)
    async with manager.writer_session() as session:
        session.add(signal("racing", "market_strategy_signal", timestamp))
    started, finish_update = asyncio.Event(), asyncio.Event()
    snapshot_read, finish_response = asyncio.Event(), asyncio.Event()
    original_read = ReviewEngine.build_review
    reads = 0

    async def refresh(self, **kwargs):
        started.set()
        await finish_update.wait()
        self.repository.session.add(outcome("racing", "tp1_hit", timestamp))
        await self.repository.session.flush()

    async def delayed_read(self, *args, **kwargs):
        nonlocal reads
        result = await original_read(self, *args, **kwargs)
        reads += 1
        if reads == 1:
            snapshot_read.set()
            await finish_response.wait()
        return result

    monkeypatch.setattr(StrategyOutcomeEngine, "update_signal_outcomes", refresh)
    monkeypatch.setattr(StrategyOutcomeEngine, "is_verified_observation", lambda *args: True)
    monkeypatch.setattr(ReviewEngine, "build_review", delayed_read)
    receipt = review_refresh.ensure_review_refresh(None, None)
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            pending = asyncio.create_task(client.get("/api/v1/strategy/review"))
            await asyncio.wait_for(snapshot_read.wait(), timeout=5)
            finish_update.set()
            assert (await review_jobs.wait(receipt.job_id, timeout_seconds=5)).status == "success"
            finish_response.set()
            response = await asyncio.wait_for(pending, timeout=5)
            assert response.json()["summary"]["pending_signals"] == 1
            assert response.json()["refresh_job"]["status"] in {"queued", "running"}
            latest = await client.get("/api/v1/strategy/review")
            assert latest.json()["summary"]["closed_signals"] == 1
            assert latest.json()["refresh_job"]["status"] == "success"
    finally:
        finish_update.set()
        finish_response.set()


def test_review_openapi_exposes_the_refresh_receipt():
    schemas = create_app(enable_lifespan=False).openapi()["components"]["schemas"]
    assert "refresh_job" in schemas["StrategyReviewRead"]["properties"]
    assert "RefreshReceipt" in schemas


@pytest.mark.asyncio
async def test_auto_signal_uses_utc_day_and_is_not_suppressed_by_setup(owned_api, monkeypatch):
    manager, _ = owned_api
    when = datetime(2024, 1, 1, 23, 59, tzinfo=UTC)
    monkeypatch.setattr(strategy_service, "_utc_now", lambda: when)
    async with manager.writer_session() as session:
        session.add(signal("setup", "strategy_setup", when))
        await session.flush()
        service = strategy_service.StrategySignalService(MarketRepository(session))
        for _ in range(2):
            await service._auto_save(
                "btc-usdt-perp",
                "1h",
                {},
                {
                    "strategy_state": "LONG_TRIGGERED",
                    "primary_strategy": {"take_profit_2": Decimal("0.000000000000000001")},
                },
                {},
            )
        records = (
            await session.scalars(
                select(StrategySignal).where(StrategySignal.signal_type == "market_strategy_signal")
            )
        ).all()
        assert len(records) == 1
        assert records[0].signal_source == "ai_strategy_auto"
        assert records[0].signal_ts.replace(tzinfo=UTC) == when
        assert records[0].metadata_json["take_profit_2"] == "1E-18"


@pytest.mark.asyncio
async def test_review_rates_use_closed_outcomes_as_both_numerator_and_denominator(
    owned_api, monkeypatch
):
    manager, _ = owned_api
    # Aggregation here is isolated from the independently tested evidence contract.
    monkeypatch.setattr(StrategyOutcomeEngine, "is_verified_observation", lambda *args: True)
    when = datetime(2024, 1, 1, 23, 59, tzinfo=UTC)
    statuses = {"one": "tp1_hit", "two": "stop_hit", "three": "active", "four": "active"}
    async with manager.writer_session() as session:
        for key, status in statuses.items():
            session.add(signal(key, "market_strategy_signal", when))
            session.add(outcome(key, status, when))
        await session.flush()
        review = await ReviewEngine(MarketRepository(session)).build_review(update_outcomes=False)
    assert review["summary"]["closed_signals"] == 2
    assert review["summary"]["expectation_match_rate"] == 50.0


def database_failure():
    return OperationalError("test", {}, RuntimeError("isolated database failure"))


@pytest.mark.asyncio
async def test_snapshot_cache_read_and_write_failures_propagate(monkeypatch):
    repo = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(side_effect=database_failure()),
        upsert_page_snapshot_cache=AsyncMock(side_effect=RuntimeError("partial write")),
    )
    builder = StrategySnapshotBuilder(repo)
    with pytest.raises(OperationalError):
        await builder._load_lower_tf_snapshot(instrument="btc-usdt-perp", lower_tf="1h")
    with pytest.raises(RuntimeError, match="partial write"):
        await builder._persist_strategy_cache("btc-usdt-perp", "1h", {})
    monkeypatch.setattr(
        "app.services.structure.snapshot_service.StructureSnapshotService.get_bundle",
        AsyncMock(side_effect=database_failure()),
    )
    with pytest.raises(OperationalError):
        await builder._structure_payload("btc-usdt-perp", "1h")


@pytest.mark.asyncio
async def test_snapshot_stops_after_market_context_database_failure(monkeypatch):
    from app.services.strategy_signal import snapshot_builder

    for cls in (
        snapshot_builder.AnalysisBundleService,
        snapshot_builder.AlertsBundleService,
        snapshot_builder.MonitoringDashboardService,
    ):
        monkeypatch.setattr(cls, "get_bundle", AsyncMock(return_value=object()))
    monkeypatch.setattr(StrategySnapshotBuilder, "_structure_payload", AsyncMock(return_value={}))
    monkeypatch.setattr(
        snapshot_builder.MarketContextBuilder,
        "get_context",
        AsyncMock(side_effect=database_failure()),
    )
    repo = SimpleNamespace(upsert_page_snapshot_cache=AsyncMock())
    with pytest.raises(OperationalError):
        await StrategySnapshotBuilder(repo).build("btc-usdt-perp", "1h")
    repo.upsert_page_snapshot_cache.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_horizon_rebuild_rolls_back_partial_writes_and_keeps_lkg(
    owned_api, monkeypatch
):
    manager, _ = owned_api
    key = rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    old = {"snapshot_key": "btc-usdt-perp:old", "status": "ready", "value": "unchanged"}
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="strategy_unified",
            instrument_id="btc-usdt-perp",
            payload_json=old,
            status="ready",
            cache_state="fresh",
        )

    async def partial_rebuild(self, instrument_id, timeframe):
        self.repository.session.add(signal("partial", "strategy_setup", datetime.now(UTC)))
        await self.repository.session.flush()
        raise RuntimeError("failed after partial horizon write")

    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(MarketContextBuilder, "get_context", AsyncMock(return_value={}))
    monkeypatch.setattr(
        strategy_service.StrategySignalService,
        "get_bundle",
        AsyncMock(return_value={"status": "ready", "cache_state": "fresh", "decision": {"ok": 1}}),
    )
    monkeypatch.setattr(
        strategy_service.StrategySignalService, "build_bundle_uncached", partial_rebuild
    )
    with pytest.raises(RuntimeError, match="failed after partial horizon write"):
        await rebuild_job._rebuild_operation("btc-usdt-perp", reason="test")
    async with manager.writer_session() as session:
        assert await session.scalar(select(func.count()).select_from(StrategySignal)) == 0
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        assert cached.payload_json == old


@pytest.mark.asyncio
async def test_degraded_precompute_preserves_lkg_and_rolls_back_its_facts(owned_api, monkeypatch):
    from app.services.strategy_unified.unified_service import UnifiedStrategyService

    manager, _ = owned_api
    task = next(
        item
        for item in PrecomputeTaskPlanner().build_tasks(
            PrecomputeHintRequest(
                current_page="strategy",
                instrument_id="btc-usdt-perp",
                timeframe="1d",
                candidates=["strategy_unified"],
                reason="strategy_bundle_published",
                priority=9,
            )
        )
        if item.page_type == "strategy_unified"
    )
    old = {"snapshot_key": "btc-usdt-perp:old", "status": "ready", "value": "unchanged"}
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=task.cache_key,
            page_type="strategy_unified",
            instrument_id="btc-usdt-perp",
            payload_json=old,
            status="ready",
            cache_state="fresh",
        )

    async def degraded_build(self, instrument_id, *, force=False):
        self.repository.session.add(
            signal("partial-precompute", "strategy_setup", datetime.now(UTC))
        )
        await self.repository.session.flush()
        return {"snapshot_key": "btc-usdt-perp:degraded", "status": "degraded"}

    monkeypatch.setattr(UnifiedStrategyService, "build_unified_strategy", degraded_build)
    with pytest.raises(RuntimeError, match="preserving_previous_snapshot"):
        async with manager.writer_session() as session:
            await PrecomputeService()._execute_task(MarketRepository(session), task)
    async with manager.writer_session() as session:
        assert await session.scalar(select(func.count()).select_from(StrategySignal)) == 0
        cached = await MarketRepository(session).get_page_snapshot_cache(task.cache_key)
        assert cached.payload_json == old


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cache_state", "decision_state", "price"),
    [
        ("missing", "pending", None),
        ("stale", "ready", "100"),
        ("fresh", "pending", "100"),
        ("fresh", "ready", None),
        ("fresh", "ready", "NaN"),
        ("fresh", "ready", "0"),
    ],
)
async def test_strategy_never_builds_from_missing_stale_or_invalid_analysis(
    monkeypatch, cache_state, decision_state, price
):
    from app.services.strategy_signal import snapshot_builder

    analysis = SimpleNamespace(
        model_dump=lambda **kwargs: {"cache_state": cache_state, "decision_state": decision_state}
    )
    blank = SimpleNamespace(model_dump=lambda **kwargs: {})
    monkeypatch.setattr(
        snapshot_builder.AnalysisBundleService, "get_bundle", AsyncMock(return_value=analysis)
    )
    monkeypatch.setattr(
        snapshot_builder.AlertsBundleService, "get_bundle", AsyncMock(return_value=blank)
    )
    monkeypatch.setattr(
        snapshot_builder.MonitoringDashboardService, "get_bundle", AsyncMock(return_value=blank)
    )
    monkeypatch.setattr(StrategySnapshotBuilder, "_structure_payload", AsyncMock(return_value={}))
    monkeypatch.setattr(
        snapshot_builder.MarketContextBuilder,
        "get_context",
        AsyncMock(return_value=SimpleNamespace()),
    )
    monkeypatch.setattr(
        "app.services.market_reference_price.select_reference_price",
        lambda *args, **kwargs: {"price": price},
    )
    repo = SimpleNamespace(upsert_page_snapshot_cache=AsyncMock())
    with pytest.raises(StrategyInputUnavailable, match="strategy_analysis_unavailable"):
        await StrategySnapshotBuilder(repo).build("btc-usdt-perp", "15m")
    repo.upsert_page_snapshot_cache.assert_not_awaited()


@pytest.mark.asyncio
async def test_cold_strategy_job_preserves_lkg_without_inventing_a_price(owned_api, monkeypatch):
    from app.services.strategy_signal import snapshot_builder

    manager, _ = owned_api
    key = rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    old = {"snapshot_key": "btc-usdt-perp:old", "status": "ready", "value": "unchanged"}
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="strategy_unified",
            instrument_id="btc-usdt-perp",
            payload_json=old,
            status="ready",
            cache_state="fresh",
        )
    blank = SimpleNamespace(model_dump=lambda **kwargs: {})
    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(
        snapshot_builder.AlertsBundleService, "get_bundle", AsyncMock(return_value=blank)
    )
    monkeypatch.setattr(
        snapshot_builder.MonitoringDashboardService, "get_bundle", AsyncMock(return_value=blank)
    )
    monkeypatch.setattr(StrategySnapshotBuilder, "_structure_payload", AsyncMock(return_value={}))
    monkeypatch.setattr(
        snapshot_builder.MarketContextBuilder,
        "get_context",
        AsyncMock(return_value=SimpleNamespace()),
    )
    with pytest.raises(StrategyInputUnavailable, match="strategy_analysis_unavailable"):
        await rebuild_job._rebuild_operation("btc-usdt-perp", reason="cold")
    async with manager.writer_session() as session:
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        assert cached.payload_json == old
        assert await session.scalar(select(func.count()).select_from(StrategySignal)) == 0


@pytest.mark.asyncio
async def test_missing_horizons_fetch_outside_writer_with_bounded_independent_sessions(
    owned_api, monkeypatch
):
    from app.services.analysis_bundle import AnalysisBundleService

    manager, _ = owned_api
    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    active, peak = 0, 0
    read_sessions, published = [], set()

    async def read(self, instrument, timeframe, window):
        ready = timeframe == "1w" or timeframe in published
        state = "fresh" if ready else "missing"
        return SimpleNamespace(
            cache_state=state, freshness_state=state, decision_state="ready" if ready else "pending"
        )

    async def fetch(self, instrument, timeframe, window):
        nonlocal active, peak
        assert manager._writer_owner is not asyncio.current_task()
        read_sessions.append(self.repository.session)
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.05)
        finally:
            active -= 1
        return timeframe

    async def publish(self, instrument, timeframe, window, *, prepared_inputs):
        assert manager._writer_owner is asyncio.current_task()
        assert prepared_inputs == timeframe
        published.add(timeframe)
        return SimpleNamespace(cache_state="fresh", freshness_state="fresh", decision_state="ready")

    monkeypatch.setattr(AnalysisBundleService, "get_bundle", read)
    monkeypatch.setattr(AnalysisBundleService, "prepare_inputs", fetch)
    monkeypatch.setattr(AnalysisBundleService, "refresh_bundle", publish)
    await rebuild_job._prepare_analysis_inputs("btc-usdt-perp")
    assert published == {"30d", "1d", "4h", "1h", "15m"}
    assert len({id(session) for session in read_sessions}) == 5
    assert peak == 3
    assert not manager._write_lock.locked()


@pytest.mark.asyncio
async def test_failed_analysis_fetch_cancels_other_horizons_and_preserves_lkg(
    owned_api, monkeypatch
):
    from app.services.analysis_bundle import AnalysisBundleService

    manager, _ = owned_api
    key = rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    old = {"snapshot_key": "btc-usdt-perp:old", "status": "ready", "value": "unchanged"}
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="strategy_unified",
            instrument_id="btc-usdt-perp",
            payload_json=old,
            status="ready",
            cache_state="fresh",
        )
    cancelled = []

    async def read(self, instrument, timeframe, window):
        return SimpleNamespace(
            cache_state="missing", freshness_state="missing", decision_state="pending"
        )

    async def fetch(self, instrument, timeframe, window):
        if timeframe == "30d":
            await asyncio.sleep(0)
            raise RuntimeError("real provider failed")
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(timeframe)

    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(AnalysisBundleService, "get_bundle", read)
    monkeypatch.setattr(AnalysisBundleService, "prepare_inputs", fetch)
    with pytest.raises(RuntimeError, match="real provider failed"):
        await rebuild_job._rebuild_operation("btc-usdt-perp", reason="test")
    assert cancelled
    async with manager.writer_session() as session:
        assert (await MarketRepository(session).get_page_snapshot_cache(key)).payload_json == old


@pytest.mark.asyncio
async def test_old_fresh_snapshot_with_missing_prices_is_not_served_or_scanned(
    owned_api, monkeypatch
):
    from app.api.v1.endpoints import strategy
    from app.services.strategy_unified.opportunity_scanner import OpportunityScanner

    manager, app = owned_api
    key = rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    old = {
        "instrument_id": "btc-usdt-perp",
        "snapshot_key": "old-unverified",
        "status": "ready",
        "timeframe_stack": [
            {
                "timeframe": tf,
                "current_price": "100" if tf == "1M" else None,
                "raw_status": {"cache_state": "computed"},
            }
            for tf in ("1M", "1w", "1d", "4h", "1h", "15m")
        ],
        "opportunity_decisions": {tf: {"trade_timeframe": tf} for tf in ("1w", "1d", "4h")},
    }
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="strategy_unified",
            instrument_id="btc-usdt-perp",
            payload_json=old,
            status="ready",
            cache_state="fresh",
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        )
    monkeypatch.setattr(
        strategy,
        "enqueue_unified_rebuild",
        lambda *args, **kwargs: RefreshReceipt(
            job_id="repair", scope="strategy_unified", status="queued", created_at=datetime.now(UTC)
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/strategy/unified", params={"instrument_id": "btc-usdt-perp"}
        )
    assert response.status_code == 200
    body = response.json()
    assert body["snapshot_key"] is None and body["system_availability"] == "updating"
    assert body["degraded_components"] == ["strategy_unified_snapshot_unverified"]
    assert body["unified_state"]["risk_level"] is None and body["refresh_job"]["job_id"] == "repair"
    async with manager.session() as session:
        repository = MarketRepository(session)
        assert (await repository.get_page_snapshot_cache(key)).payload_json == old
        scan = await OpportunityScanner(repository).scan_published(["btc-usdt-perp"], {})
    assert len(scan.matrix) == 3
    assert all(
        item.cache_state == "missing" and item.direction_label == "数据准备中"
        for item in scan.matrix
    )
    assert scan.ranked == []


@pytest.mark.asyncio
async def test_legacy_strategy_with_no_price_cannot_be_read_or_saved(owned_api, monkeypatch):
    from app.services.cache_registry import strategy_bundle_cache_key

    manager, app = owned_api
    invalid = {
        "cache_state": "fresh",
        "snapshot_at": datetime.now(UTC),
        "current_price": None,
        "decision": {"strategy_state": "LONG_TRIGGERED"},
        "snapshot": {},
    }
    monkeypatch.setattr(
        strategy_service.StrategySignalService, "get_bundle", AsyncMock(return_value=invalid)
    )
    monkeypatch.setattr(
        strategy_service.StrategySignalService,
        "enqueue_refresh",
        AsyncMock(return_value={"queued_keys": [strategy_bundle_cache_key("btc-usdt-perp", "1h")]}),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/strategy/bundle", params={"instrument_id": "btc-usdt-perp", "timeframe": "1h"}
        )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "strategy_published_snapshot_invalid"
    async with manager.writer_session() as session:
        service = strategy_service.StrategySignalService(MarketRepository(session))
        persist = AsyncMock()
        monkeypatch.setattr(service, "_persist_signal", persist)
        with pytest.raises(strategy_service.StrategySignalUnavailable):
            await service.save_signal("btc-usdt-perp", "1h")
        persist.assert_not_awaited()
