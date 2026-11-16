"""Tracked rebuild jobs for the unified strategy snapshot (AGENTS §九.2, E9).

冷缓存读取只写 precompute hint 不算完成：``/strategy/unified`` 的冷读 /
stale / 强制刷新统一包装成 targeted refresh job，返回稳定回执
（job_id / status / poll_after_ms / error），浏览器据此轮询
``/refresh-jobs/{job_id}`` 而不是盲目重读整个 payload。

关键边界：
- 同一品种的活动任务用稳定 dedupe key 去重，重复冷读 / 强制刷新返回
  同一份回执，不会叠加并发重建。
- T5 写事务拆分（AGENTS §九.4）：重算（六周期准备 + 统一合成）在只读
  session 完成，事实写入记入 write journal；writer 只做「输入身份重查 +
  整批写入 + 发布」短事务，任何失败整批回滚、保留旧快照；策略审计对在
  独立 writer session 落库。每个构建有 180 秒边界，取消时完整回滚。
- 发布的是原始构建 payload，与 precompute worker 相同；价格新鲜度由
  读路径 price_guard 统一裁决，job 内不重复裁决也不据其再入队。
- 任务生命周期由 RefreshJobService 持久化；进程重启后 queued/running
  回执标记为 failed，浏览器轮询拿到明确失败而不是永久等待。
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from app.core.db import db_manager
from app.core.timeframes import normalize_instrument_id
from app.repositories.market_repository import MarketRepository
from app.schemas.refresh import RefreshReceipt
from app.services.analysis_bundle import AnalysisBundleService
from app.services.btc_derivatives.live_service import btc_derivatives_live_service
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    expires_at_for_page,
    strategy_unified_cache_key,
)
from app.services.refresh_jobs import refresh_job_service
from app.services.strategy_signal.errors import StrategyInputUnavailable
from app.services.strategy_unified.contracts import TIMEFRAME_SPECS
from app.services.strategy_unified.publication import ensure_degraded_does_not_replace_lkg
from app.services.strategy_unified.unified_service import UnifiedStrategyService
from app.services.strategy_unified.write_journal import (
    InputIdentityRecorder,
    StrategyWriteJournal,
    verify_inputs_unchanged,
)

logger = logging.getLogger(__name__)

_JOB_SCOPE = "strategy_unified"
REBUILD_TIMEOUT_SECONDS = 180


def _dedupe_key(instrument_id: str) -> str:
    return f"{_JOB_SCOPE}:{instrument_id}"


async def _prepare_dependencies() -> None:
    # This may rebuild and publish the canonical dashboard from a real local
    # source cache. Run before acquiring the strategy writer; MarketContext's
    # shared producer is subsequently a strictly published-only read.
    try:
        await btc_derivatives_live_service.dashboard(force=False)
    except Exception as exc:
        # This is independent background evidence. Keep its missing state in
        # MarketContext instead of failing every asset's strategy publication.
        # Cancellation still propagates and the outer job deadline stays fixed.
        logger.warning("strategy_context_dependency_unavailable: %s", exc, exc_info=True)


async def _prepare_analysis_inputs(instrument: str) -> None:
    """Publish missing closed analyses before acquiring the strategy writer.

    Each horizon gets its own read session; only its short publication enters
    the writer gate. A failed provider read aborts the unified rebuild while
    leaving existing published strategy snapshots intact.
    """
    semaphore = asyncio.Semaphore(3)

    async def prepare(spec) -> None:
        timeframe = spec.cache
        async with semaphore:
            async with db_manager.session() as session:
                service = AnalysisBundleService(MarketRepository(session))
                existing = await service.get_bundle(instrument, timeframe, "default")
                if (
                    existing.cache_state == "fresh"
                    and existing.freshness_state == "fresh"
                    and existing.decision_state == "ready"
                ):
                    return
                prepared = await service.prepare_inputs(instrument, timeframe, "default")
            async with db_manager.writer_session() as session:
                service = AnalysisBundleService(MarketRepository(session))
                existing = await service.get_bundle(instrument, timeframe, "default")
                if (
                    existing.cache_state == "fresh"
                    and existing.freshness_state == "fresh"
                    and existing.decision_state == "ready"
                ):
                    return
                published = await service.refresh_bundle(
                    instrument, timeframe, "default", prepared_inputs=prepared
                )
                if (
                    published.cache_state != "fresh"
                    or published.freshness_state != "fresh"
                    or published.decision_state != "ready"
                ):
                    raise StrategyInputUnavailable(
                        f"strategy_analysis_unavailable:{instrument}:{timeframe}:"
                        f"{published.cache_state or 'missing'}"
                    )
            logger.info(
                "strategy_analysis_prepared: instrument=%s timeframe=%s", instrument, timeframe
            )

    tasks = [asyncio.create_task(prepare(spec)) for spec in TIMEFRAME_SPECS]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _rebuild_operation(
    instrument_id: str, *, reason: str, job_id: str | None = None
) -> dict[str, str]:
    """Job body: recompute outside the writer, then publish and audit in split sessions."""
    instrument = normalize_instrument_id(instrument_id)
    started = time.perf_counter()
    phase = "preparing_dependencies"

    def report(value: str, progress: int) -> None:
        nonlocal phase
        phase = value
        if job_id:
            refresh_job_service.report(job_id, phase=phase, progress=progress)

    # T5：重算出锁。六周期准备与统一合成为只读 + 纯计算（并发读 session、
    # 输入身份固定），事实写入只记入 journal 不落库；writer 短事务做
    # 「输入身份重查 + 整批写入 + 发布」，任一步失败整体回滚保旧快照。
    try:
        async with asyncio.timeout(REBUILD_TIMEOUT_SECONDS):
            report("preparing_dependencies", 5)
            await _prepare_dependencies()
            report("preparing_analysis", 10)
            await _prepare_analysis_inputs(instrument)
            report("computing_strategy", 20)
            journal = StrategyWriteJournal()
            async with db_manager.session() as read_session:
                recorder = InputIdentityRecorder(MarketRepository(read_session))
                payload = await UnifiedStrategyService(
                    recorder,
                    write_journal=journal,
                    session_source=db_manager,
                ).build_unified_strategy(
                    instrument,
                    force=True,
                )
            cache_key = strategy_unified_cache_key(instrument)
            report("waiting_writer", 55)
            async with db_manager.writer_session() as writer_session:
                repository = MarketRepository(writer_session)
                report("verifying_inputs", 60)
                await verify_inputs_unchanged(
                    repository, recorder, skip_cache_keys=journal.written_cache_keys
                )
                await ensure_degraded_does_not_replace_lkg(repository, cache_key, payload)
                report("writing_facts", 75)
                await journal.apply(repository)
                now = datetime.now(timezone.utc)
                report("publishing_strategy", 90)
                await repository.upsert_page_snapshot_cache(
                    cache_key=cache_key,
                    page_type="strategy_unified",
                    instrument_id=instrument,
                    timeframe=None,
                    payload_json=payload,
                    status="ready",
                    cache_state="fresh" if payload.get("status") != "degraded" else "stale",
                    snapshot_at=now,
                    data_ts=now,
                    expires_at=expires_at_for_page("strategy_unified", now, timeframe="1d"),
                    source_updated_at=now,
                    source_version=CACHE_SOURCE_VERSION,
                    cost_ms=int((time.perf_counter() - started) * 1000),
                    meta_json={"reason": reason, "lane": "refresh_job"},
                )
            report("recording_audit", 95)
            await _replay_audit(journal)
    except TimeoutError as exc:
        message = (
            f"strategy_unified_rebuild_timeout: instrument={instrument} "
            f"phase={phase} limit={REBUILD_TIMEOUT_SECONDS}s"
        )
        logger.error(message)
        raise RuntimeError(message) from exc
    logger.info(
        "strategy_unified_rebuild_published: instrument=%s reason=%s snapshot_key=%s",
        instrument,
        reason,
        payload.get("snapshot_key"),
    )
    return {"cache_key": cache_key, "snapshot_key": str(payload.get("snapshot_key") or "")}


async def _replay_audit(journal: StrategyWriteJournal) -> None:
    """Persist the strategy decision pair in its own writer session.

    主发布与策略审计分属不同 session（AGENTS §九.4）：审计失败以明确错误
    让 job 记 failed（可重试，decision_id 由输入身份确定、重放幂等），
    已发布的快照不因审计边界失败而回滚。
    """
    request = journal.audit_request
    if request is None:
        return
    async with db_manager.writer_session() as audit_session:
        await UnifiedStrategyService(MarketRepository(audit_session)).replay_audit_request(request)
    logger.info("strategy_audit_replayed: instrument=%s", request.get("instrument"))


def enqueue_unified_rebuild(instrument_id: str, *, reason: str) -> RefreshReceipt:
    """Enqueue (or join) the tracked rebuild job for one instrument."""
    instrument = normalize_instrument_id(instrument_id)
    receipt = refresh_job_service.enqueue(
        scope=_JOB_SCOPE,
        dedupe_key=_dedupe_key(instrument),
        operation=lambda: _rebuild_operation(instrument, reason=reason, job_id=receipt.job_id),
    )
    return receipt
