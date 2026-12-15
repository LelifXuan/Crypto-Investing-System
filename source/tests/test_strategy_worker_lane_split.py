"""T5-residual 清偿回归：strategy worker 分支的读写分离。

旧兜底分支在 writer 会话内全程做 cache_only 构建 + 发布；修复后构建在读
session（事实写入 defer 进 StrategyWriteJournal），writer 短事务做
「journal.apply + 发布」。三组断言：

1. 构建期 writer 锁空闲（``db_manager._writer_depth == 0``）且快照发布成功；
2. journal 延迟事实在 writer 事务内被串行落库（probe 行存在）；
3. 构建失败时 error 快照语义与 refresh_bundle except 分支一致（有 ready LKG
   则保留，无则写 error）。
"""

from __future__ import annotations

import asyncio

import pytest
from test_precompute import precompute_db as precompute_db

from app.core.config import settings
from app.core.db import db_manager
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.cache_registry import strategy_bundle_cache_key
from app.services.precompute import PrecomputeService
from app.services.strategy_signal.service import StrategySignalService
from app.services.strategy_unified.unified_service import UnifiedStrategyService
from app.workers import precompute_worker as module

INSTRUMENT = "btc-usdt-perp"
TIMEFRAME = "1d"


def _worker(monkeypatch) -> PrecomputeService:
    service = PrecomputeService()
    monkeypatch.setattr(service, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(module, "precompute_service", service)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(settings, "worker_profile", "desktop_light")
    monkeypatch.setattr(module.StorageMaintenanceService, "run", lambda *_: asyncio.sleep(0))
    return service


async def _enqueue_strategy(service: PrecomputeService, reason: str = "precompute") -> str:
    receipt = await service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="strategy",
            instrument_id=INSTRUMENT,
            timeframe=TIMEFRAME,
            reason=reason,
            candidates=["strategy"],
            priority=2,
        )
    )
    return receipt.queued_keys[0]


def _stub_unified_build(monkeypatch) -> None:
    async def stub_unified(self, instrument_id: str, force: bool = False) -> dict:
        return {"status": "ready", "generated_at": None}

    monkeypatch.setattr(UnifiedStrategyService, "build_unified_strategy", stub_unified)


async def _run_until_completed(service: PrecomputeService, key: str, worker) -> None:
    for _ in range(6):
        await service.process_next(
            None, run_task=worker._run_task, save_failure=worker._save_failure
        )
        status = await service.task_status(key)
        if status.status in {"completed", "error"}:
            return
    raise AssertionError(f"task {key} did not finish: {await service.task_status(key)}")


@pytest.mark.asyncio
async def test_strategy_lane_releases_writer_during_build(precompute_db, monkeypatch):
    service = _worker(monkeypatch)
    _stub_unified_build(monkeypatch)
    await _enqueue_strategy(service)
    writer_depth_during_build: list[int] = []

    async def stub_build(self, instrument_id: str, timeframe: str) -> dict:
        writer_depth_during_build.append(db_manager._writer_depth)
        return {"status": "ready", "generated_at": None}

    monkeypatch.setattr(StrategySignalService, "build_bundle_uncached", stub_build)

    worker = module.PrecomputeWorker()
    await _run_until_completed(service, strategy_bundle_cache_key(INSTRUMENT, TIMEFRAME), worker)

    assert writer_depth_during_build == [0], "构建期不得持有 writer 锁"
    async with db_manager.session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(
            strategy_bundle_cache_key(INSTRUMENT, TIMEFRAME)
        )
    assert row is not None and row.status == "ready"
    assert row.payload_json.get("cache_state") == "fresh"


@pytest.mark.asyncio
async def test_strategy_lane_applies_journal_facts_before_publish(precompute_db, monkeypatch):
    service = _worker(monkeypatch)
    await _enqueue_strategy(service)
    journal_used: list[bool] = []

    async def stub_build(self, instrument_id: str, timeframe: str) -> dict:
        journal = self.write_journal
        assert journal is not None, "worker 分支必须传入 write_journal"
        journal_used.append(True)

        async def probe_factory(repository: MarketRepository) -> None:
            await repository.upsert_page_snapshot_cache(
                cache_key="strategy-journal-probe",
                page_type="strategy_probe",
                payload_json={"applied": True},
                status="ready",
            )

        journal.defer("probe", probe_factory)
        return {"status": "ready", "generated_at": None}

    monkeypatch.setattr(StrategySignalService, "build_bundle_uncached", stub_build)

    worker = module.PrecomputeWorker()
    _stub_unified_build(monkeypatch)
    await _run_until_completed(service, strategy_bundle_cache_key(INSTRUMENT, TIMEFRAME), worker)

    assert journal_used == [True]
    async with db_manager.session() as session:
        probe = await MarketRepository(session).get_page_snapshot_cache("strategy-journal-probe")
    assert probe is not None and probe.payload_json.get("applied") is True, (
        "journal 延迟事实必须在 writer 事务内落库（旧分支直接丢弃）"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("has_lkg", [True, False])
async def test_strategy_lane_build_error_snapshot_semantics(precompute_db, monkeypatch, has_lkg):
    service = _worker(monkeypatch)
    await _enqueue_strategy(service)
    key = strategy_bundle_cache_key(INSTRUMENT, TIMEFRAME)
    if has_lkg:
        async with db_manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key=key,
                page_type="strategy",
                status="ready",
                payload_json={"snapshot": "old"},
            )

    async def failing_build(self, instrument_id: str, timeframe: str) -> dict:
        raise RuntimeError("strategy provider unavailable")

    monkeypatch.setattr(StrategySignalService, "build_bundle_uncached", failing_build)

    worker = module.PrecomputeWorker()
    _stub_unified_build(monkeypatch)
    await _run_until_completed(service, key, worker)
    assert (await service.task_status(key)).status == "error"
    async with db_manager.session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(key)
    if has_lkg:
        assert row.status == "ready" and row.payload_json == {"snapshot": "old"}
    else:
        assert row.status == "error" and row.last_error == "strategy provider unavailable"


@pytest.mark.asyncio
async def test_unified_lane_applies_journal_facts_before_publish(precompute_db, monkeypatch):
    """T5-unified-lane 回归：worker unified 分支的 journal 事实必须落库。

    修复前该 lane 构建期经 StrategySignalService defer 的事实从未 apply（全应用
    唯一 apply 点在 rebuild_job），发布时被丢弃。stub 构建向 journal defer 一个
    probe 行，断言其随快照发布在同一 writer 事务内落库。
    """
    from app.services.cache_registry import strategy_unified_cache_key

    service = _worker(monkeypatch)
    unified_key = strategy_unified_cache_key(INSTRUMENT)
    # 与 test_precompute_planner_strategy_unified_candidate 同构造：page 必须是
    # "strategy"（矩阵键），candidate 指到 strategy_unified。
    await service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="strategy",
            instrument_id=INSTRUMENT,
            timeframe="1d",
            reason="startup_critical_snapshot",
            visible=False,
            candidates=["strategy_unified"],
            priority=2,
        )
    )
    journal_used: list[bool] = []

    async def stub_unified(self, instrument_id: str, force: bool = False) -> dict:
        journal = self.write_journal
        assert journal is not None, "worker unified 分支必须传入 write_journal"
        journal_used.append(True)

        async def probe_factory(repository: MarketRepository) -> None:
            await repository.upsert_page_snapshot_cache(
                cache_key="unified-journal-probe",
                page_type="unified_probe",
                payload_json={"applied": True},
                status="ready",
            )

        journal.defer("probe", probe_factory)
        return {"status": "ready", "generated_at": None}

    monkeypatch.setattr(UnifiedStrategyService, "build_unified_strategy", stub_unified)

    worker = module.PrecomputeWorker()
    await _run_until_completed(service, unified_key, worker)

    assert journal_used == [True]
    async with db_manager.session() as session:
        repository = MarketRepository(session)
        probe = await repository.get_page_snapshot_cache("unified-journal-probe")
        snapshot = await repository.get_page_snapshot_cache(unified_key)
    assert probe is not None and probe.payload_json.get("applied") is True, (
        "unified lane 的 journal 延迟事实必须在 writer 事务内落库（修复前被丢弃）"
    )
    assert snapshot is not None and snapshot.status == "ready"
