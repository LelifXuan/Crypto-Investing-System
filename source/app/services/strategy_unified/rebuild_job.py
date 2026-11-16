"""Tracked rebuild jobs for the unified strategy snapshot (AGENTS §九.2, E9).

冷缓存读取只写 precompute hint 不算完成：``/strategy/unified`` 的冷读 /
stale / 强制刷新统一包装成 targeted refresh job，返回稳定回执
（job_id / status / poll_after_ms / error），浏览器据此轮询
``/refresh-jobs/{job_id}`` 而不是盲目重读整个 payload。

关键边界：
- 同一品种的活动任务用稳定 dedupe key 去重，重复冷读 / 强制刷新返回
  同一份回执，不会叠加并发重建。
- 构建会写入 setup / audit 事实，统一进入 writer gate，覆盖构建、发布与提交；
  每个构建有 180 秒边界，扫描按品种串行执行，取消时完整回滚。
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
    """Job body: rebuild the unified snapshot with its own sessions and publish it."""
    instrument = normalize_instrument_id(instrument_id)
    started = time.perf_counter()
    phase = "preparing_dependencies"

    def report(value: str, progress: int) -> None:
        nonlocal phase
        phase = value
        if job_id:
            refresh_job_service.report(job_id, phase=phase, progress=progress)

    # The builder persists setup and audit facts, so this is a write
    # transaction even before the page snapshot is published. Hold the gate
    # through commit/rollback, including cancellation and timeout.
    try:
        async with asyncio.timeout(REBUILD_TIMEOUT_SECONDS):
            report("preparing_dependencies", 5)
            await _prepare_dependencies()
            report("preparing_analysis", 10)
            await _prepare_analysis_inputs(instrument)
            report("waiting_writer", 15)
            async with db_manager.writer_session() as writer_session:
                report("building_strategy", 25)
                repository = MarketRepository(writer_session)
                payload = await UnifiedStrategyService(repository).build_unified_strategy(
                    instrument,
                    force=True,
                )
                cache_key = strategy_unified_cache_key(instrument)
                await ensure_degraded_does_not_replace_lkg(repository, cache_key, payload)
                now = datetime.now(timezone.utc)
                report("publishing_strategy", 95)
                await MarketRepository(writer_session).upsert_page_snapshot_cache(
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


def enqueue_unified_rebuild(instrument_id: str, *, reason: str) -> RefreshReceipt:
    """Enqueue (or join) the tracked rebuild job for one instrument."""
    instrument = normalize_instrument_id(instrument_id)
    receipt = refresh_job_service.enqueue(
        scope=_JOB_SCOPE,
        dedupe_key=_dedupe_key(instrument),
        operation=lambda: _rebuild_operation(instrument, reason=reason, job_id=receipt.job_id),
    )
    return receipt
