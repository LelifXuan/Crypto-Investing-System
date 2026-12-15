from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    CurrentUser,
    get_db_session,
    get_db_writer_session,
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
from app.schemas.strategy_unified import ShadowValidationRead, StrategyUnifiedRead
from app.services.cache_registry import (
    cache_status,
    strategy_bundle_cache_key,
    strategy_scan_cache_key,
    strategy_unified_cache_key,
)
from app.services.precompute import precompute_service
from app.services.strategy_signal.input_contract import is_usable_price
from app.services.strategy_signal.review_engine import ReviewEngine
from app.services.strategy_signal.review_refresh import ensure_review_refresh
from app.services.strategy_signal.rule_version import SCAN_RULE_VERSION
from app.services.strategy_signal.service import StrategySignalService, StrategySignalUnavailable
from app.services.strategy_unified.cached_pcr_projection import project_cached_pcr_shadow
from app.services.strategy_unified.price_guard import (  # noqa: F401  (re-export)
    _block_cached_strategy_for_price as _block_cached_strategy_for_price,
)
from app.services.strategy_unified.price_guard import (
    _guard_cached_strategy,
)
from app.services.strategy_unified.publication import has_usable_period_prices
from app.services.strategy_unified.rebuild_job import enqueue_unified_rebuild
from app.services.strategy_unified.rule_projection import current_rule, project_previous_rule
from app.services.strategy_unified.scan_refresh import ensure_scan_refresh, filter_scan_scope
from app.services.strategy_unified.scan_safety import guard_scan_execution
from app.services.strategy_unified.shadow_validation import (
    OUTCOME_VERSION,
    ShadowValidationService,
    project_cached_shadow_validation,
)
from app.services.us_stock_references import US_STOCK_IDS

# 2026-10-11 (E9): the live mark-price guard moved to the service layer so the
# background rebuild job and this read path share one implementation. The
# imports above keep the historical names bound in this module for their
# existing import sites (including tests).

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/strategy",
    tags=["strategy"],
    responses={409: {"description": "策略不可用或标的仅供图表参考（reference_only_instrument）"}},
)


def _instrument(value: str) -> str:
    instrument = normalize_instrument_id(value)
    if instrument in US_STOCK_IDS:
        raise HTTPException(status_code=409, detail={"code": "reference_only_instrument"})
    return instrument


def _timeframe(value: str) -> str:
    return normalize_timeframe_for_cache(value)


async def _read_legacy_strategy_bundle(repository, instrument_id: str, timeframe: str) -> dict:
    """Never rebuild a missing or malformed strategy inside an HTTP read."""
    service = StrategySignalService(repository)
    instrument = _instrument(instrument_id)
    period = _timeframe(timeframe)
    bundle = await service.get_bundle(instrument, period)
    if bundle.get("cache_state") == "missing" and bundle.get("snapshot_at") is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "strategy_snapshot_pending",
                "refresh_task_key": bundle.get("refresh_task_key"),
            },
            headers={"Retry-After": "3"},
        )
    decision = bundle.get("decision")
    if (
        not isinstance(decision, dict)
        or not decision.get("strategy_state")
        or not is_usable_price(bundle.get("current_price"))
    ):
        receipt = await service.enqueue_refresh(instrument, period, reason="bundle_shape_guard")
        keys = receipt.get("queued_keys", []) if isinstance(receipt, dict) else []
        expected = strategy_bundle_cache_key(instrument, period)
        key = expected if expected in keys else None
        raise HTTPException(
            status_code=503,
            detail={"code": "strategy_published_snapshot_invalid", "refresh_task_key": key},
            headers={"Retry-After": "3"},
        )
    return bundle


@router.get(
    "/bundle",
    response_model=StrategyBundleRead,
    responses={
        503: {
            "description": "Strategy snapshot is pending or invalid; "
            "detail includes a refresh task key when available"
        }
    },
)
async def get_strategy_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """Read a published decision; unavailable inputs schedule background work."""
    return await _read_legacy_strategy_bundle(MarketRepository(session), instrument_id, timeframe)


@router.get(
    "/decision",
    responses={
        503: {
            "description": "Strategy snapshot is pending or invalid; "
            "detail includes a refresh task key when available"
        }
    },
)
async def get_strategy_decision(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    bundle = await _read_legacy_strategy_bundle(MarketRepository(session), instrument_id, timeframe)
    return bundle["decision"]


def _degraded_payload(instrument_id: str, reason: str) -> dict[str, object]:
    """Minimal payload returned when the unified strategy service fails entirely."""
    return {
        "instrument_id": instrument_id,
        "generated_at": None,
        "status": "degraded",
        "system_availability": "updating",
        "degraded": True,
        "degraded_components": [reason],
        "prewarm_status": "idle",
        "refresh_state": "degraded",
        "refresh_limitations": [f"service raised: {reason}"],
        "unified_state": {
            "code": "SYSTEM_UNAVAILABLE",
            "label": "数据准备中",
            "instruction": "统一策略服务暂时不可用，已自动触发后台预热，请稍候刷新。",
            "permission": None,
            "risk_level": None,
            "current_price": None,
        },
        "horizon_views": {},
        "horizon_governance": {},
        "market_operation": {"chain": {}, "summary": ""},
        "timeframe_stack": [],
        "trade_plans": [],
        "risk_alerts": [],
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
    snapshot_unusable = bool(
        cache is not None
        and cache.payload_json
        and not has_usable_period_prices(cache.payload_json)
    )
    payload_is_degraded = bool(
        cache is not None
        and (
            (cache.payload_json or {}).get("status") == "degraded"
            or snapshot_unusable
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
        payload = project_cached_shadow_validation(
            project_cached_pcr_shadow(dict(cache.payload_json))
        )
        payload.setdefault("instrument_id", normalized_instrument)
        if not current_rule(payload):
            payload = project_previous_rule(payload)
            receipt = enqueue_unified_rebuild(
                normalized_instrument, reason="strategy_rule_version_changed"
            )
            payload["refresh_job"] = receipt.model_dump(mode="json")
            return payload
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
    reason = (
        "strategy_unified_snapshot_unverified"
        if snapshot_unusable
        else "strategy_unified_cache_missing"
    )
    payload = _degraded_payload(normalized_instrument, reason=reason)
    payload["prewarm_status"] = "enqueued"
    payload["refresh_state"] = "missing"
    payload["refresh_limitations"] = [
        "历史策略快照缺少可用的周期价格；后台重建任务已排队，可轮询进度。"
        if snapshot_unusable
        else "统一策略快照尚未发布；后台重建任务已排队，refresh_job.job_id 可轮询进度。"
    ]
    payload["refresh_job"] = receipt.model_dump(mode="json")
    return payload


@router.get("/shadow-validation", response_model=ShadowValidationRead)
async def get_shadow_validation(
    instrument_id: str = Query(default="btc-usdt-perp"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await ShadowValidationService(MarketRepository(session)).build_report(
        _instrument(instrument_id),
        update_outcomes=False,
    )


@router.post("/shadow-validation/refresh", response_model=ShadowValidationRead)
async def refresh_shadow_validation(
    instrument_id: str = Query(default="btc-usdt-perp"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    instrument = _instrument(instrument_id)
    service = ShadowValidationService(MarketRepository(session))
    outcomes, update = await service.prepare_outcomes(instrument, limit=5000)
    # End the read transaction before waiting for the writer. A second request
    # may have published the same decision while this one was calculating.
    await session.rollback()
    if outcomes:
        async with db_manager.writer_session() as writer:
            repository = MarketRepository(writer)
            existing = await repository.existing_strategy_decision_outcome_ids(
                [outcome.decision_id for outcome in outcomes], outcome_version=OUTCOME_VERSION
            )
            for outcome in outcomes:
                if outcome.decision_id in existing:
                    continue
                await repository.add_strategy_decision_outcome(outcome)
                existing.add(outcome.decision_id)
                update["created"] += 1
    report = await service.build_report(instrument)
    report["update"] = update
    return report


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
    session: AsyncSession = Depends(get_db_writer_session),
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
    session: AsyncSession = Depends(get_db_writer_session),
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
    """Return saved diagnostic observations and a tracked background refresh."""
    instrument = _instrument(instrument_id) if instrument_id else None
    period = _timeframe(timeframe) if timeframe else None
    # Capture the receipt before reading. If the job commits during this read,
    # the conservative queued/running receipt prompts the caller to reread;
    # a success receipt captured afterward could mislabel an older snapshot.
    receipt = ensure_review_refresh(instrument, period)
    result = await ReviewEngine(MarketRepository(session)).build_review(
        instrument, period, update_outcomes=False
    )
    result["refresh_job"] = receipt
    if receipt.status in {"queued", "running"}:
        result["review_warnings"].append("当前展示已保存结果，后台正在更新价格观察")
    elif receipt.status == "failed":
        result["review_warnings"].append("后台更新失败，已保存结果仍可查看；稍后重新读取可重试")
    return result


@router.get("/scan")
async def get_strategy_scan(
    force: bool = Query(default=False),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """Read published strategy cells without synchronous strategy computation.

    Active Crypto instruments only, including when serving a previous publication.
    Missing/stale inputs enqueue one deduped background job. ``cache_meta.refresh_job``
    carries a RefreshReceipt, polled through GET /refresh-jobs/{job_id}. Each completed
    asset is published incrementally. Terminal attempts have a five-minute automatic
    retry cooldown; force=true explicitly retries/rebuilds all assets in background.
    No availability state grants trade permission.
    """
    from app.services.strategy_unified.opportunity_scanner import (
        SCAN_INSTRUMENT_IDS,
        scan_inputs_newer_than_scan,
    )

    now = datetime.now(timezone.utc)
    cache_key = strategy_scan_cache_key()
    stored: dict = {}
    try:
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            cache = await repository.get_page_snapshot_cache(cache_key)
            if cache and isinstance(cache.payload_json, dict):
                stored = filter_scan_scope(cache.payload_json)
            if stored and (stored.get("matrix") or stored.get("instruments")):
                payload = dict(stored)
                meta = dict(payload.get("cache_meta") or {})
                needs_refresh = cache_status(cache) != "fresh" or await scan_inputs_newer_than_scan(
                    repository, cache
                )
                needs_refresh = needs_refresh or meta.get("rule_version") != SCAN_RULE_VERSION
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
                    payload["matrix"] = _historical_scan_cells(payload.get("matrix"))
                    payload["ranked"] = []
                else:
                    meta["source"] = "cache"
                meta["served_at"] = now.isoformat()
                payload["cache_meta"] = meta
                return ensure_scan_refresh(guard_scan_execution(payload), force=force)
            instruments = await repository.list_instruments()
            cold = _scan_unavailable(now, source="warming")
            cold["instruments"] = [
                i.instrument_id for i in instruments if i.instrument_id in SCAN_INSTRUMENT_IDS
            ]
            return ensure_scan_refresh(cold, force=force)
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
            payload["matrix"] = _historical_scan_cells(payload.get("matrix"))
            payload["ranked"] = []
            return payload
        return _scan_unavailable(now, source="error")
    return _scan_unavailable(now, source="warming")


def _historical_scan_cells(matrix: object) -> list[dict]:
    """Keep published directions visible while withdrawing executable levels."""
    if not isinstance(matrix, list):
        return []
    return [
        {
            **item,
            "cache_state": "stale"
            if item.get("cache_state") == "fresh"
            else item.get("cache_state"),
            "qualified": False,
            "position_cap": "observe",
            "leverage_hint": "仅观察",
            "entry_zone": [],
            "stop_loss": None,
            "take_profit_1": None,
            "horizon_target": None,
            "first_risk_reward": None,
            "expected_move_pct": None,
        }
        for item in matrix
        if isinstance(item, dict)
    ]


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
