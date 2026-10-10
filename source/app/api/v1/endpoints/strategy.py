from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    CurrentUser,
    get_db_session,
    require_roles,
)
from app.core.db import db_manager
from app.core.timeframes import normalize_instrument_id, normalize_timeframe_for_cache
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest, PrecomputeHintResponse
from app.schemas.strategy import (
    StrategyBundleRead,
    StrategyReviewRead,
    StrategySignalSaveRead,
    StrategySnapshotRequest,
    StrategySnapshotSaveRead,
)
from app.schemas.strategy_unified import StrategyUnifiedRead
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    cache_status,
    expires_at_for_scan,
    strategy_scan_cache_key,
    strategy_unified_cache_key,
)
from app.services.precompute import precompute_service
from app.services.strategy_signal.review_engine import ReviewEngine
from app.services.strategy_signal.service import StrategySignalService, StrategySignalUnavailable
from app.services.strategy_unified.price_guard import (  # noqa: F401  (re-export)
    _block_cached_strategy_for_price as _block_cached_strategy_for_price,
)
from app.services.strategy_unified.price_guard import (
    _guard_cached_strategy,
)
from app.services.strategy_unified.rebuild_job import enqueue_unified_rebuild
from app.services.strategy_unified.shadow_validation import ShadowValidationService

# 2026-10-11 (E9): the live mark-price guard moved to the service layer so the
# background rebuild job and this read path share one implementation. The
# imports above keep the historical names bound in this module for their
# existing import sites (including tests).

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/strategy", tags=["strategy"])


def _instrument(value: str) -> str:
    return normalize_instrument_id(value)


def _timeframe(value: str) -> str:
    return normalize_timeframe_for_cache(value)


@router.get("/bundle", response_model=StrategyBundleRead)
async def get_strategy_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """Read one validated decision bundle.

    Poisoned-row guard (2026-09-23): ``strategy_bundle:*`` rows written
    before the snapshot/bundle key split carry the raw *snapshot* under
    ``decision`` (no ``strategy_state``) and fail ``StrategyBundleRead``
    validation with 15 errors → HTTP 500. If the cached row is not a
    decision, rebuild synchronously instead of serving it: the rebuild
    path (refresh_bundle → build_bundle_uncached) always produces a
    validated decision and overwrites the bad row.
    """
    service = StrategySignalService(MarketRepository(session))
    bundle = await service.get_bundle(
        _instrument(instrument_id),
        _timeframe(timeframe),
    )
    if not isinstance((bundle or {}).get("decision"), dict) or not (
        bundle.get("decision") or {}
    ).get("strategy_state"):
        bundle = await service.refresh_bundle(
            _instrument(instrument_id),
            _timeframe(timeframe),
            reason="bundle_shape_guard",
        )
    return bundle


@router.get("/decision")
async def get_strategy_decision(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    bundle = await StrategySignalService(MarketRepository(session)).get_bundle(
        _instrument(instrument_id),
        _timeframe(timeframe),
    )
    return bundle["decision"]


def _degraded_payload(instrument_id: str, reason: str) -> dict[str, object]:
    """Minimal payload returned when the unified strategy service fails entirely."""
    return {
        "instrument_id": instrument_id,
        "generated_at": None,
        "status": "degraded",
        "degraded": True,
        "degraded_components": [reason],
        "prewarm_status": "idle",
        "refresh_state": "degraded",
        "refresh_limitations": [f"service raised: {reason}"],
        "unified_state": {
            "code": "DATA_DEGRADED",
            "label": "数据质量不足",
            "instruction": "统一策略服务暂时不可用，已自动触发后台预热，请稍候刷新。",
            "permission": "observe",
            "risk_level": "high",
            "current_price": None,
        },
        "horizon_views": {},
        "horizon_governance": {
            "position_cap": "0%",
            "allowed_sides": [],
            "higher_timeframe_constraint": {
                "direction": "NEUTRAL",
                "rule": "上游数据缺失",
                "source_timeframes": [],
            },
            "lower_timeframe_driver": {
                "direction": "NEUTRAL",
                "rule": "上游数据缺失",
                "source_timeframes": [],
            },
            "upgrade_path": [],
            "invalidation_path": [],
        },
        "market_operation": {"chain": {}, "summary": ""},
        "timeframe_stack": [],
        "trade_plans": [],
        "risk_alerts": [
            {
                "label": "统一策略服务异常",
                "category": "service_failure",
                "severity": "warning",
                "evidence": [reason],
            }
        ],
        "risk_groups": {},
        "monitoring_focus": [],
        "event_watch": [],
        "evidence_trace": [],
        "narrative": {"headline": "", "layers": [], "watchlist": [], "action": ""},
        "snapshot_key": None,
        "payload_hash": None,
    }


@router.get("/unified", response_model=StrategyUnifiedRead)
async def get_unified_strategy(
    instrument_id: str = Query(default="btc-usdt-perp"),
    force: bool = Query(default=False),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    # 2026-10-11 (E9, AGENTS §九.3): this handler only reads published
    # snapshots — pure reads use the shared read session; every write happens
    # inside the tracked rebuild job's own short writer session.
    normalized_instrument = _instrument(instrument_id)
    repository = MarketRepository(session)
    cache_key = strategy_unified_cache_key(normalized_instrument)
    if force:
        # A forced rebuild used to run the 10-18 s unified synthesis
        # synchronously inside this GET while holding the writer session. It
        # is now a tracked background job: the caller gets a stable receipt
        # back immediately, polls /refresh-jobs/{job_id}, and re-reads with
        # bypassCache once the job publishes. Repeated force calls for the
        # same instrument dedupe onto the same job (§九.2).
        receipt = enqueue_unified_rebuild(
            normalized_instrument, reason="strategy_unified_forced_rebuild"
        )
        payload = _degraded_payload(normalized_instrument, reason="strategy_unified_forced_rebuild")
        payload["prewarm_status"] = "enqueued"
        payload["refresh_state"] = "requested"
        payload["refresh_limitations"] = [
            "强制刷新已转入后台任务；请携带 refresh_job.job_id 轮询进度，"
            "完成后 bypass 缓存重读并核对快照身份。"
        ]
        payload["refresh_job"] = receipt.model_dump(mode="json")
        return payload
    cache = await repository.get_page_snapshot_cache(cache_key)
    status = cache_status(cache)
    # 2026-07-25: the cache row may say "fresh" while the cached
    # payload's status is "degraded" (e.g. row was written during a
    # cold prewarm, or older rebuild races). Returning a degraded
    # payload as if it were ready means the frontend renders a panel
    # full of empty-state copies ("暂无周期证据 / 数据不足") with no
    # signal that the system is still working. We treat such rows as
    # "stale" so the read-path falls through to the cold-read branch
    # below, which enqueues a tracked rebuild and returns a payload with
    # refresh_limitations + the proper banner-visible prewarm_status.
    if cache is not None and cache.payload_json:
        cached_payload_status = (cache.payload_json or {}).get("status")
        if not all(
            tf in ((cache.payload_json or {}).get("opportunity_decisions") or {})
            for tf in ("1w", "1d", "4h")
        ):
            status = "stale"
        if cached_payload_status == "degraded" and status not in {
            "missing",
            "error",
            "warming",
            "stale",
        }:
            logger.info(
                "strategy_unified_cache_stale_degraded: instrument=%s, "
                "row_state=%s, components=%s — falling through to cold read",
                normalized_instrument,
                status,
                (cache.payload_json or {}).get("degraded_components"),
            )
            status = "stale"
    # A degraded payload (empty shell) is never worth serving even as
    # LKG — it carries no operation cards / evidence, so the panel
    # would render empty-state copies either way. LKG-serving applies
    # only to complete snapshots whose TTL simply lapsed. A "ready"
    # payload with partial degraded_components is still LKG-worthy
    # (the frontend banner lists the failing components).
    payload_is_degraded = bool(
        cache is not None
        and (
            (cache.payload_json or {}).get("status") == "degraded"
            or not all(
                tf in ((cache.payload_json or {}).get("opportunity_decisions") or {})
                for tf in ("1w", "1d", "4h")
            )
        )
    )
    if (
        cache is not None
        and cache.payload_json
        and status in {"fresh", "stale"}
        and not payload_is_degraded
    ):
        payload = dict(cache.payload_json)
        payload.setdefault("instrument_id", normalized_instrument)
        payload["cache_state"] = status
        # 2026-08-07 (AGENTS.md §九.2): an expired-but-present cache row
        # serves its last-known-good payload with a stale_revalidating
        # marker instead of falling through to an empty degraded shell.
        # The old behaviour (status in {"missing","error","stale"} →
        # cold-read) blanked the strategy detail panel every TTL period;
        # when external data sources were slow the panel stayed stuck on
        # "统一策略服务暂时不可用" even though a complete snapshot existed.
        payload["refresh_state"] = payload.get("refresh_state") or (
            "stale_revalidating" if status == "stale" else "cache_only"
        )
        payload["prewarm_status"] = "ready" if status == "fresh" else "enqueued"
        # The live-price guard's invalidation flag is deliberately dropped.
        #
        # The guard also reports an invalidation when the plan's own levels
        # have been left behind by the mark price. Those levels are
        # structural — they come from the candles, not from the current
        # price — so `build_unified_strategy` reproduces the same geometry
        # and the guard invalidates it again. Enqueueing on every read
        # therefore re-derived the same dead plan forever (a full rebuild is
        # 10-18 s per instrument) while the payload kept claiming a
        # recompute was in flight. The scheduled precompute refresh (120 s /
        # 600 s per timeframe) already re-derives on new candles, and the
        # detail drawer offers an explicit rebuild button.
        payload, _ = await _guard_cached_strategy(repository, normalized_instrument, payload)
        # Only a cache-freshness problem is worth a rebuild here. Since E9 the
        # rebuild is a tracked job: the served LKG payload carries the receipt
        # so the drawer polls /refresh-jobs/{job_id} instead of blind re-reads.
        if status != "fresh":
            receipt = enqueue_unified_rebuild(
                normalized_instrument, reason="strategy_unified_stale_read"
            )
            payload["refresh_job"] = receipt.model_dump(mode="json")
        return payload
    # Cold / degraded cache (§九.2): enqueueing a bare precompute hint does not
    # make the cold read trackable. Answer with a tracked rebuild job receipt;
    # the shell keeps its system-availability semantics — no price, direction
    # or risk is manufactured from a missing snapshot.
    receipt = enqueue_unified_rebuild(normalized_instrument, reason="strategy_unified_cold_read")
    payload = _degraded_payload(normalized_instrument, reason="strategy_unified_cache_missing")
    payload["prewarm_status"] = "enqueued"
    payload["refresh_state"] = "missing"
    payload["refresh_limitations"] = [
        "统一策略快照尚未发布；后台重建任务已排队，refresh_job.job_id 可轮询进度。"
    ]
    payload["refresh_job"] = receipt.model_dump(mode="json")
    return payload


@router.get("/shadow-validation")
async def get_shadow_validation(
    instrument_id: str = Query(default="btc-usdt-perp"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await ShadowValidationService(MarketRepository(session)).build_report(
        _instrument(instrument_id),
        update_outcomes=False,
    )


@router.post("/shadow-validation/refresh")
async def refresh_shadow_validation(
    instrument_id: str = Query(default="btc-usdt-perp"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    return await ShadowValidationService(MarketRepository(session)).build_report(
        _instrument(instrument_id),
        update_outcomes=True,
    )


@router.post("/refresh", response_model=PrecomputeHintResponse)
async def refresh_strategy_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    del session
    return await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="strategy",
            instrument_id=_instrument(instrument_id),
            timeframe=_timeframe(timeframe),
            reason="manual_strategy_refresh",
            visible=True,
            candidates=["strategy"],
            priority=1,
        )
    )


@router.post("/prewarm")
async def prewarm_strategy_dependencies(
    instrument_id: str = Query(default="btc-usdt-perp"),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """Fire-and-forget background refresh of monitoring/derivatives/macro.

    Called by the SPA on mount when the strategy payload is missing or
    degraded. Returns immediately; actual work happens in the background
    worker via precompute_service.enqueue_hint().
    """
    response = await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="strategy",
            instrument_id=_instrument(instrument_id),
            timeframe="1d",
            reason="strategy_cold_start",
            visible=False,
            candidates=[
                "strategy_unified",
                "strategy",
                "market_context",
                "monitoring",
                "macro",
                "btc_derivatives",
            ],
            priority=2,
        )
    )
    return {
        "status": response.status,
        "accepted": response.accepted,
        "queued": response.queued,
        "deduped": response.deduped,
        "eta_seconds": 30,
        "queued_keys": response.queued_keys,
    }


@router.post("/signals", response_model=StrategySignalSaveRead)
async def save_strategy_signal(
    payload: StrategySnapshotRequest,
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    try:
        return await StrategySignalService(MarketRepository(session)).save_signal(
            _instrument(payload.instrument_id),
            _timeframe(payload.timeframe),
        )
    except StrategySignalUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/decision/snapshot", response_model=StrategySnapshotSaveRead)
async def save_strategy_decision_snapshot(
    payload: StrategySnapshotRequest,
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    try:
        saved = await StrategySignalService(MarketRepository(session)).save_signal(
            _instrument(payload.instrument_id),
            _timeframe(payload.timeframe),
        )
    except StrategySignalUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "decision_id": saved["signal_key"],
        "input_hash": saved["input_hash"],
        "model_version": saved["model_version"],
        "config_version": saved["config_version"],
        "payload": saved["payload"],
    }


@router.get("/review", response_model=StrategyReviewRead)
async def get_strategy_review(
    instrument_id: str | None = Query(default=None),
    timeframe: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await ReviewEngine(MarketRepository(session)).build_review(
        _instrument(instrument_id) if instrument_id else None,
        _timeframe(timeframe) if timeframe else None,
    )


@router.get("/scan")
async def get_strategy_scan(
    force: bool = Query(default=False),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """Read or reproject a matrix from the same published strategies as detail."""
    import dataclasses

    from app.services.strategy_unified.opportunity_scanner import (
        OpportunityScanner,
        scan_inputs_newer_than_scan,
    )

    now = datetime.now(timezone.utc)
    cache_key = strategy_scan_cache_key()
    if force:
        # A fresh scan must never publish transient unified calculations: the
        # detail drawer reads published unified snapshots. Otherwise clicking
        # refresh can make the matrix disagree with the drawer immediately.
        try:
            async with db_manager.session() as session:
                repository = MarketRepository(session)
                instruments = await repository.list_instruments()
                instrument_ids = [i.instrument_id for i in instruments if i.instrument_id]
                instrument_codes = {
                    i.instrument_id: getattr(i, "base_ccy", None)
                    or getattr(i, "symbol", None)
                    or i.instrument_id
                    for i in instruments
                    if i.instrument_id
                }
                result = await OpportunityScanner(repository).scan_published(
                    instrument_ids, instrument_codes
                )
            payload = dataclasses.asdict(result)
            published_at = datetime.now(timezone.utc)
            expiry = expires_at_for_scan(published_at)
            payload["cache_meta"]["fresh_until"] = expiry.isoformat()
            async with db_manager.writer_session() as session:
                repository = MarketRepository(session)
                await repository.upsert_page_snapshot_cache(
                    cache_key=cache_key,
                    page_type="strategy_scan",
                    payload_json=payload,
                    status="ready",
                    cache_state="fresh",
                    snapshot_at=published_at,
                    data_ts=published_at,
                    expires_at=expiry,
                    source_version=CACHE_SOURCE_VERSION,
                )
            return payload
        except Exception:
            logger.exception("strategy/scan forced execution failed")
            return _scan_unavailable(now, source="error")

    stored: dict = {}
    try:
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            cache = await repository.get_page_snapshot_cache(cache_key)
            stored = cache.payload_json if cache and isinstance(cache.payload_json, dict) else {}
            if stored and (stored.get("matrix") or stored.get("instruments")):
                payload = dict(stored)
                meta = dict(payload.get("cache_meta") or {})
                needs_refresh = cache_status(cache) != "fresh" or await scan_inputs_newer_than_scan(
                    repository, cache
                )
                # Pre-identity scan rows cannot be safely paired with a
                # detail drawer when unified publication changes between reads.
                needs_refresh = needs_refresh or any(
                    item.get("qualified") and not item.get("source_snapshot_key")
                    for item in payload.get("matrix", [])
                    if isinstance(item, dict)
                )
                if needs_refresh:
                    meta["source"] = "stale_revalidating"
                    meta["message"] = "后台正在更新扫描；当前展示上次发布的结果。"
                    payload["matrix"] = [
                        {**item, "cache_state": "stale", "qualified": False}
                        if item.get("cache_state") == "fresh"
                        else item
                        for item in payload.get("matrix", [])
                    ]
                    payload["ranked"] = []
                else:
                    meta["source"] = "cache"
                meta["served_at"] = now.isoformat()
                payload["cache_meta"] = meta
                return payload
    except Exception:
        logger.exception("strategy/scan published snapshot read failed")
        if stored:
            payload = dict(stored)
            payload["cache_meta"] = {
                **(payload.get("cache_meta") or {}),
                "source": "stale_revalidating",
                "message": "扫描状态暂不可核验；当前展示上次发布的结果。",
                "served_at": now.isoformat(),
            }
            payload["matrix"] = [
                {**item, "cache_state": "stale", "qualified": False}
                if item.get("cache_state") == "fresh"
                else item
                for item in payload.get("matrix", [])
            ]
            payload["ranked"] = []
            return payload
        return _scan_unavailable(now, source="error")
    return _scan_unavailable(now, source="warming")


def _scan_unavailable(now: datetime, *, source: str) -> dict:
    message = (
        "扫描快照尚未发布；后台会独立计算并自动更新。"
        if source == "warming"
        else "扫描快照暂不可用，请稍后重试。"
    )
    return {
        "scanned_at": now.isoformat(),
        "instruments": [],
        "timeframes": ["1w", "1d", "4h"],
        "matrix": [],
        "ranked": [],
        "cache_meta": {
            "fresh_until": now.isoformat(),
            "source": source,
            "instruments_scanned": 0,
            "opportunities_found": 0,
            "message": message,
        },
    }
