"""T5 策略写事务拆分守卫（tech-debt 20261030 后续优化判断 #1）。

验收面：
- journal 事实写入延后到 writer 阶段按序重放，失败整批回滚、旧快照保留；
- 输入身份固定：写入前重查发现并发输入变更即中止发布；
- 重算（六周期 + 统一合成）不持 writer 锁，journal 重放才持锁；
- 策略审计对在独立 writer session 落库（与主发布分 session），失败不回滚
  已发布快照、重放幂等；
- 复盘/影子结果更新不在重算事务内（update_outcomes=False 合同）；
- 冷读 job 回执带阶段推进，真实任务日志含发布与审计行。
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import StrategyDecision, StrategySignal
from app.repositories.market_repository import MarketRepository
from app.services.strategy_signal.service import apply_signal_insert
from app.services.strategy_unified import rebuild_job
from app.services.strategy_unified.write_journal import (
    InputIdentityLedger,
    InputIdentityRecorder,
    StrategyInputChanged,
    StrategyWriteJournal,
    verify_inputs_unchanged,
)


@pytest.fixture
async def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 't5.db').as_posix()}"
    )
    db = DatabaseManager()
    await db.connect()
    await db.create_schema()
    try:
        yield db
    finally:
        await db.disconnect()


async def _seed_old_snapshot(manager, key: str, payload: dict) -> None:
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="strategy_unified",
            instrument_id="btc-usdt-perp",
            payload_json=payload,
            status="ready",
            cache_state="fresh",
        )


def _ready_payload() -> dict:
    return {
        "instrument_id": "btc-usdt-perp",
        "status": "ready",
        "snapshot_key": "btc-usdt-perp:new",
    }


def _signal_row(key: str) -> StrategySignal:
    return StrategySignal(
        signal_key=key,
        signal_type="market_strategy_signal",
        instrument_id="btc-usdt-perp",
        timeframe="1h",
        signal_ts=datetime.now(UTC),
        direction="long",
        signal_state="LONG_TRIGGERED",
    )


def _deferred_signal(journal: StrategyWriteJournal, key: str) -> None:
    row = _signal_row(key)
    journal.defer(
        "signal_insert",
        lambda repository: apply_signal_insert(repository, row, auto_save=False),
    )


def _audit_request() -> dict:
    return {
        "instrument": "btc-usdt-perp",
        "snapshot": {"price": "100"},
        "active_state": {},
        "trade_decision": {"status": "WAIT", "side": "NONE"},
        "shadow_resolution": {"permission": "observe", "tactical_direction": "NEUTRAL"},
        "signals": [],
        "cross_validation": {},
        "active_confidence": 0,
        "shadow_confidence": 0,
    }


def _stub_service(build, *, replay=None):
    """UnifiedStrategyService double; build(self, instrument, *, force)."""

    class _Stub:
        def __init__(self, repository, write_journal=None, session_source=None) -> None:
            self.repository = repository
            self.write_journal = write_journal
            self.session_source = session_source

        async def build_unified_strategy(self, instrument, *, force=False):
            return await build(self, instrument, force=force)

        async def replay_audit_request(self, request):
            if replay is not None:
                return await replay(self, request)
            return {"status": "recorded", "decision_ids": []}

    return _Stub


# ---------------------------------------------------------------------------
# journal 基础行为
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_journal_replays_deferred_writes_in_order_on_the_writer_repository():
    journal = StrategyWriteJournal()
    replayed = []

    async def first(repository):
        replayed.append(("first", repository))

    async def second(repository):
        replayed.append(("second", repository))

    journal.defer("setup_insert", first)
    journal.defer("signal_insert", second)
    assert journal.pending_kinds == ["setup_insert", "signal_insert"]
    writer = object()
    await journal.apply(writer)
    assert [name for name, _ in replayed] == ["first", "second"]
    assert all(repository is writer for _, repository in replayed)


@pytest.mark.asyncio
async def test_write_journal_accepts_only_one_audit_request():
    journal = StrategyWriteJournal()
    journal.record_audit(_audit_request())
    with pytest.raises(RuntimeError, match="already_recorded"):
        journal.record_audit(_audit_request())


# ---------------------------------------------------------------------------
# 输入身份固定
# ---------------------------------------------------------------------------


def _row(source_updated_at, snapshot_at, data_ts):
    return SimpleNamespace(
        source_updated_at=source_updated_at, snapshot_at=snapshot_at, data_ts=data_ts
    )


@pytest.mark.asyncio
async def test_input_identity_ledger_is_shared_across_horizon_recorders():
    ledger = InputIdentityLedger()
    rows = {
        "k1": _row(datetime(2026, 1, 1, tzinfo=UTC), None, None),
        "k2": _row(datetime(2026, 1, 2, tzinfo=UTC), None, None),
    }

    class Repo:
        async def get_page_snapshot_cache(self, cache_key):
            return rows.get(cache_key)

    first = InputIdentityRecorder(Repo(), ledger=ledger)
    second = InputIdentityRecorder(Repo(), ledger=ledger)
    await first.get_page_snapshot_cache("k1")
    await second.get_page_snapshot_cache("k2")
    # 两个周期 recorder 汇入同一身份面。
    assert set(second.pinned_identity) == {"k1", "k2"}
    # 后续读到不同身份 = 输入漂移。
    rows["k1"] = _row(datetime(2026, 1, 3, tzinfo=UTC), None, None)
    await second.get_page_snapshot_cache("k1")
    assert second.drifted_cache_keys == {"k1"}


@pytest.mark.asyncio
async def test_verify_inputs_unchanged_aborts_when_another_writer_changes_a_pinned_input(
    manager,
):
    key = "strategy_bundle:btc-usdt-perp:1h:v1"
    base = datetime(2026, 1, 1, tzinfo=UTC)

    async def upsert(moment):
        async with manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key=key,
                page_type="strategy",
                instrument_id="btc-usdt-perp",
                timeframe="1h",
                payload_json={"decision": {"v": moment.isoformat()}},
                status="ready",
                cache_state="fresh",
                snapshot_at=moment,
                data_ts=moment,
                source_updated_at=moment,
            )

    await upsert(base)
    async with manager.session() as session:
        recorder = InputIdentityRecorder(MarketRepository(session))
        row = await recorder.get_page_snapshot_cache(key)
        assert row is not None
    # 计算期结束（只读 session 已关）；pin 面留在 recorder 里等待写入前重查。
    async with manager.writer_session() as session:
        await verify_inputs_unchanged(MarketRepository(session), recorder)
    # 模拟并发写者改动输入 → 写入前重查中止。
    await upsert(base + timedelta(minutes=5))
    async with manager.writer_session() as session:
        with pytest.raises(StrategyInputChanged, match="before_write"):
            await verify_inputs_unchanged(MarketRepository(session), recorder)
    # 自产自行（输出行）不参与输入重查。
    async with manager.writer_session() as session:
        await verify_inputs_unchanged(MarketRepository(session), recorder, skip_cache_keys={key})


# ---------------------------------------------------------------------------
# 事务拆分：重算出锁、写入入锁、失败整批回滚
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rebuild_compute_runs_outside_the_writer_lock_and_apply_holds_it(
    manager, monkeypatch
):
    journal_seen = {}
    compute_locked = []

    async def build(service, instrument, *, force=False):
        compute_locked.append(manager._write_lock.locked())
        journal_seen["journal"] = service.write_journal

        async def assert_locked_at_apply(repository):
            journal_seen["apply_lock_state"] = manager._write_lock.locked()
            journal_seen["apply_repository"] = repository

        service.write_journal.defer("guard", assert_locked_at_apply)
        return _ready_payload()

    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(rebuild_job, "UnifiedStrategyService", _stub_service(build))
    result = await rebuild_job._rebuild_operation("btc-usdt-perp", reason="test")
    assert result["snapshot_key"] == "btc-usdt-perp:new"
    assert compute_locked == [False], "重算阶段不得持有 writer 锁"
    assert journal_seen["apply_lock_state"] is True, "journal 重放必须发生在 writer 事务内"
    assert isinstance(journal_seen["apply_repository"], MarketRepository)


@pytest.mark.asyncio
async def test_failed_publication_rolls_back_every_deferred_fact_and_keeps_old_snapshot(
    manager, monkeypatch
):
    key = rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    old = {"snapshot_key": "btc-usdt-perp:old", "status": "ready", "value": "unchanged"}
    await _seed_old_snapshot(manager, key, old)

    async def build(service, instrument, *, force=False):
        _deferred_signal(service.write_journal, "rolled-back-fact")
        return _ready_payload()

    async def failing_upsert(self, **kwargs):
        raise RuntimeError("publish failed")

    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(rebuild_job, "UnifiedStrategyService", _stub_service(build))
    monkeypatch.setattr(MarketRepository, "upsert_page_snapshot_cache", failing_upsert)
    with pytest.raises(RuntimeError, match="publish failed"):
        await rebuild_job._rebuild_operation("btc-usdt-perp", reason="test")
    async with manager.writer_session() as session:
        assert await session.scalar(select(func.count()).select_from(StrategySignal)) == 0
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        assert cached.payload_json == old


@pytest.mark.asyncio
async def test_degraded_rebuild_rejection_leaves_no_deferred_facts_and_keeps_old_snapshot(
    manager, monkeypatch
):
    key = rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    old = {"snapshot_key": "btc-usdt-perp:old", "status": "ready", "value": "unchanged"}
    await _seed_old_snapshot(manager, key, old)

    async def build(service, instrument, *, force=False):
        _deferred_signal(service.write_journal, "degraded-fact")
        return {"status": "degraded", "snapshot_key": None}

    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(rebuild_job, "UnifiedStrategyService", _stub_service(build))
    with pytest.raises(RuntimeError, match="preserving_previous_snapshot"):
        await rebuild_job._rebuild_operation("btc-usdt-perp", reason="test")
    async with manager.writer_session() as session:
        assert await session.scalar(select(func.count()).select_from(StrategySignal)) == 0
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        assert cached.payload_json == old


@pytest.mark.asyncio
async def test_concurrent_input_change_between_compute_and_write_aborts_publication(
    manager, monkeypatch
):
    key = rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    old = {"snapshot_key": "btc-usdt-perp:old", "status": "ready", "value": "unchanged"}
    await _seed_old_snapshot(manager, key, old)
    input_key = "strategy_bundle:btc-usdt-perp:1h:v1"
    base = datetime(2026, 1, 1, tzinfo=UTC)
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=input_key,
            page_type="strategy",
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            payload_json={"decision": {}},
            status="ready",
            cache_state="fresh",
            snapshot_at=base,
            data_ts=base,
            source_updated_at=base,
        )

    async def build(service, instrument, *, force=False):
        # 首读定身份（模拟重算读取输入）。
        row = await service.repository.get_page_snapshot_cache(input_key)
        assert row is not None
        # 模拟并发写者在计算期间改动同一批输入。
        async with manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key=input_key,
                page_type="strategy",
                instrument_id="btc-usdt-perp",
                timeframe="1h",
                payload_json={"decision": {"changed": True}},
                status="ready",
                cache_state="fresh",
                snapshot_at=base + timedelta(minutes=5),
                data_ts=base + timedelta(minutes=5),
                source_updated_at=base + timedelta(minutes=5),
            )
        _deferred_signal(service.write_journal, "aborted-fact")
        return _ready_payload()

    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(rebuild_job, "UnifiedStrategyService", _stub_service(build))
    with pytest.raises(StrategyInputChanged, match="before_write"):
        await rebuild_job._rebuild_operation("btc-usdt-perp", reason="test")
    async with manager.writer_session() as session:
        assert await session.scalar(select(func.count()).select_from(StrategySignal)) == 0
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        assert cached.payload_json == old


# ---------------------------------------------------------------------------
# 审计 / 发布独立 session
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_replays_in_an_independent_writer_session_after_publication(
    manager, monkeypatch
):
    sessions = {}

    async def build(service, instrument, *, force=False):
        sessions["read"] = service.repository.session
        service.write_journal.record_audit(_audit_request())
        return _ready_payload()

    async def replay(service, request):
        assert manager._write_lock.locked() is True
        sessions["audit"] = service.repository.session
        return {"status": "recorded", "decision_ids": ["strategy:active:x", "strategy:shadow:y"]}

    async def tracking_upsert(self, **kwargs):
        sessions["publish"] = self.session
        return await real_upsert(self, **kwargs)

    real_upsert = MarketRepository.upsert_page_snapshot_cache
    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(
        rebuild_job,
        "UnifiedStrategyService",
        _stub_service(build, replay=replay),
    )
    monkeypatch.setattr(MarketRepository, "upsert_page_snapshot_cache", tracking_upsert)
    await rebuild_job._rebuild_operation("btc-usdt-perp", reason="test")
    assert {"read", "publish", "audit"} <= set(sessions)
    assert sessions["publish"] is not sessions["audit"], "审计必须独立于发布 session"
    assert sessions["audit"] is not sessions["read"], "审计不得复用重算只读 session"


@pytest.mark.asyncio
async def test_audit_failure_does_not_roll_back_the_published_snapshot(manager, monkeypatch):
    key = rebuild_job.strategy_unified_cache_key("btc-usdt-perp")
    published = _ready_payload()

    async def build(service, instrument, *, force=False):
        service.write_journal.record_audit(_audit_request())
        return published

    async def failing_replay(service, request):
        raise RuntimeError("audit session down")

    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(
        rebuild_job, "UnifiedStrategyService", _stub_service(build, replay=failing_replay)
    )
    with pytest.raises(RuntimeError, match="audit session down"):
        await rebuild_job._rebuild_operation("btc-usdt-perp", reason="test")
    async with manager.writer_session() as session:
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        assert cached.payload_json == published, "审计独立边界：审计失败不回滚已发布快照"


@pytest.mark.asyncio
async def test_replay_audit_request_writes_the_decision_pair_idempotently(manager):
    async with manager.writer_session() as session:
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
                margin_model="NONE",
                metadata_json={},
            )
        )
    from app.services.strategy_unified.unified_service import UnifiedStrategyService

    request = _audit_request()
    for _ in range(2):
        async with manager.writer_session() as session:
            await UnifiedStrategyService(MarketRepository(session)).replay_audit_request(request)
    async with manager.session() as session:
        count = await session.scalar(select(func.count()).select_from(StrategyDecision))
    assert count == 2, "active/shadow 决策对只入账一次"


# ---------------------------------------------------------------------------
# 复盘更新移出内层锁
# ---------------------------------------------------------------------------


def test_review_and_shadow_outcome_updates_stay_outside_the_recompute_transaction():
    from pathlib import Path

    from app.services.strategy_signal import service as strategy_service
    from app.services.strategy_unified import shadow_validation

    service_src = Path(strategy_service.__file__).read_text(encoding="utf-8")
    shadow_src = Path(shadow_validation.__file__).read_text(encoding="utf-8")
    assert "update_outcomes=False" in service_src, "重算内复盘读不得更新结果行"
    assert "shadow_outcome_requires_writer_transaction" in shadow_src, (
        "影子结果更新必须走独立 writer 事务"
    )


# ---------------------------------------------------------------------------
# 冷读响应与真实任务日志
# ---------------------------------------------------------------------------


@pytest.fixture
def isolated_job_service():
    from app.services.refresh_jobs import refresh_job_service

    svc = refresh_job_service
    saved = (svc._jobs, svc._dedupe, svc._tasks, svc._state_path)
    svc._jobs, svc._dedupe, svc._tasks = {}, {}, {}
    svc._state_path = None
    yield svc
    for task in svc._tasks.values():
        task.cancel()
    svc._jobs, svc._dedupe, svc._tasks, svc._state_path = saved


class _PhaseRecorder:
    def __init__(self, inner):
        self._inner = inner
        self.phases = []

    def report(self, job_id, *, phase, progress):
        self.phases.append(phase)
        return self._inner.report(job_id, phase=phase, progress=progress)

    def __getattr__(self, name):
        return getattr(self._inner, name)


@pytest.mark.asyncio
async def test_cold_read_job_reports_phases_and_writes_publish_and_audit_logs(
    manager, monkeypatch, isolated_job_service, caplog
):
    import logging

    caplog.set_level(logging.INFO)

    async def build(service, instrument, *, force=False):
        service.write_journal.record_audit(_audit_request())
        return _ready_payload()

    monkeypatch.setattr(rebuild_job, "db_manager", manager)
    monkeypatch.setattr(rebuild_job, "_prepare_dependencies", AsyncMock())
    monkeypatch.setattr(rebuild_job, "_prepare_analysis_inputs", AsyncMock())
    monkeypatch.setattr(rebuild_job, "UnifiedStrategyService", _stub_service(build))
    recorder = _PhaseRecorder(isolated_job_service)
    monkeypatch.setattr(rebuild_job, "refresh_job_service", recorder)

    receipt = rebuild_job.enqueue_unified_rebuild(
        "btc-usdt-perp", reason="strategy_unified_cold_read"
    )
    final = await isolated_job_service.wait(receipt.job_id, timeout_seconds=5)
    assert final.status == "success", final.error
    assert recorder.phases == [
        "preparing_dependencies",
        "preparing_analysis",
        "computing_strategy",
        "waiting_writer",
        "verifying_inputs",
        "writing_facts",
        "publishing_strategy",
        "recording_audit",
    ]
    assert "strategy_unified_rebuild_published" in caplog.text
    assert "strategy_audit_replayed" in caplog.text
