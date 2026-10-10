"""Tracked rebuild jobs for the unified strategy snapshot (AGENTS §九.2, E9).

冷缓存读取只写 precompute hint 不算完成：``/strategy/unified`` 的冷读 /
stale / 强制刷新统一包装成 targeted refresh job，返回稳定回执
（job_id / status / poll_after_ms / error），浏览器据此轮询
``/refresh-jobs/{job_id}`` 而不是盲目重读整个 payload。

关键边界：
- 同一品种的活动任务用稳定 dedupe key 去重，重复冷读 / 强制刷新返回
  同一份回执，不会叠加并发重建。
- 构建在独立读会话内执行（§九.3 请求路径只读已发布快照；六周期读取
  并发上限由 UnifiedDataLoader 控制），发布走短 writer 会话——writer
  锁只覆盖一次 upsert + commit，不再被 10-18s 全量重算占住（§九.4）。
- 发布的是原始构建 payload，与 precompute worker 相同；价格新鲜度由
  读路径 price_guard 统一裁决，job 内不重复裁决也不据其再入队。
- 任务生命周期由 RefreshJobService 持久化；进程重启后 queued/running
  回执标记为 failed，浏览器轮询拿到明确失败而不是永久等待。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from app.core.db import db_manager
from app.core.timeframes import normalize_instrument_id
from app.repositories.market_repository import MarketRepository
from app.schemas.refresh import RefreshReceipt
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    expires_at_for_page,
    strategy_unified_cache_key,
)
from app.services.refresh_jobs import refresh_job_service
from app.services.strategy_unified.unified_service import UnifiedStrategyService

logger = logging.getLogger(__name__)

_JOB_SCOPE = "strategy_unified"


def _dedupe_key(instrument_id: str) -> str:
    return f"{_JOB_SCOPE}:{instrument_id}"


async def _rebuild_operation(instrument_id: str, *, reason: str) -> dict[str, str]:
    """Job body: rebuild the unified snapshot with its own sessions and publish it."""
    instrument = normalize_instrument_id(instrument_id)
    started = time.perf_counter()
    async with db_manager.session() as read_session:
        repository = MarketRepository(read_session)
        payload = await UnifiedStrategyService(repository).build_unified_strategy(
            instrument,
            force=True,
        )
    cache_key = strategy_unified_cache_key(instrument)
    now = datetime.now(timezone.utc)
    async with db_manager.writer_session() as writer_session:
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
    return refresh_job_service.enqueue(
        scope=_JOB_SCOPE,
        dedupe_key=_dedupe_key(instrument),
        operation=lambda: _rebuild_operation(instrument, reason=reason),
    )
