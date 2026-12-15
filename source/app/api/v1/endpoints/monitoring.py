from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    CurrentUser,
    get_db_session,
    get_db_writer_session,
    require_roles,
)
from app.cache.shared_query_cache import shared_query_cache
from app.core.config import settings
from app.repositories.market_repository import MarketRepository
from app.schemas.market import (
    AlertEventRead,
    AlertEventStatusUpdate,
    AlertRuleRead,
    AlertsBundleRead,
    DivergenceSummaryRead,
    IndicatorDefinitionRead,
    IndicatorObservationRead,
    IndicatorRefreshRequest,
    MacroEventCalendarRead,
    MacroOverviewResponse,
    MonitoringDashboardRead,
    MonitoringPolicyRead,
    MonitoringSyncResponse,
    PrecomputeHintRequest,
    RiskEvaluationRead,
    RiskEvaluationRequest,
    VixQuoteRead,
)
from app.services.alerts_bundle import AlertsBundleService
from app.services.cache_registry import (
    cache_status,
    macro_overview_cache_key,
)
from app.services.final_decision import FinalDecisionService
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.macro.sync_pipeline import run_macro_sync
from app.services.macro.vix_quote import read_vix_quote
from app.services.monitoring_dashboard import MonitoringDashboardService
from app.services.precompute import precompute_service
from app.services.risk import RiskEngine, RiskInput

UTC = timezone.utc
router = APIRouter(tags=["monitoring"])

indicators_catalog_router = APIRouter(prefix="/indicators", tags=["indicators-monitoring"])
alerts_router = APIRouter(prefix="/alerts", tags=["alerts"])
macro_router = APIRouter(prefix="/macro", tags=["macro"])
onchain_router = APIRouter(prefix="/onchain", tags=["onchain"])

MONITORING_FRESHNESS_MAX_AGE = timedelta(days=1)


async def _latest_category_observation_ts(
    repository: MarketRepository,
    *,
    category: str,
    instrument_id: str | None = None,
    timeframe: str | None = None,
) -> datetime | None:
    items = await repository.list_indicator_observations(
        category=category,
        instrument_id=instrument_id,
        timeframe=timeframe,
        limit=1,
    )
    if not items:
        return None
    ts = items[0].observation_ts
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


async def _ensure_monitoring_category_fresh(
    session: AsyncSession,
    *,
    category: str,
    instrument_id: str | None = None,
    timeframe: str | None = None,
) -> bool:
    repository = MarketRepository(session)
    latest_ts = await _latest_category_observation_ts(
        repository,
        category=category,
        instrument_id=instrument_id,
        timeframe=timeframe,
    )
    now = datetime.now(timezone.utc)
    is_stale = latest_ts is None or latest_ts < now - MONITORING_FRESHNESS_MAX_AGE
    if not is_stale:
        return False

    service = IndicatorMonitoringService(repository)
    if category == "technical":
        await service.sync_technical(
            instrument_id=instrument_id or "btc-usdt-perp", timeframe=timeframe
        )
    elif category == "onchain":
        await service.sync_onchain()
    elif category == "macro":
        await service.seed_defaults()
        await service.sync_macro()
    else:
        return False
    return True


@router.get("/monitoring/macro-overview", response_model=MacroOverviewResponse)
async def get_macro_overview(
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    from app.services.macro.market_quotes import MacroMarketQuotes

    repository = MarketRepository(session)
    market_observations = await MacroMarketQuotes(repository).read()
    cache = await repository.get_page_snapshot_cache(macro_overview_cache_key())
    if cache is not None:
        payload = cache.payload_json.get("overview", cache.payload_json)
        freshness = cache_status(cache)
        published_at = cache.snapshot_at
        if published_at is not None and published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=UTC)
        receipt = None
        if freshness != "fresh":
            receipt = await precompute_service.enqueue_hint(
                PrecomputeHintRequest(
                    current_page="macro",
                    reason="macro_overview_stale_read",
                    visible=True,
                    candidates=["macro"],
                    priority=2,
                )
            )
        return MacroOverviewResponse.model_validate(payload).model_copy(
            update={
                "snapshot_at": published_at,
                "market_observations": market_observations,
                "freshness_state": "fresh" if freshness == "fresh" else "stale",
                "refresh_task_key": receipt.queued_keys[0]
                if receipt and receipt.queued_keys
                else None,
            }
        )

    from app.services.macro_overview import MacroOverviewService

    started = datetime.now(UTC)
    overview = await MacroOverviewService(repository).build_overview(now=started)
    receipt = await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="macro",
            reason="macro_overview_cold_read",
            visible=True,
            candidates=["macro"],
            priority=2,
        )
    )
    return overview.model_copy(
        update={
            "freshness_state": "missing",
            "market_observations": market_observations,
            "refresh_task_key": receipt.queued_keys[0] if receipt.queued_keys else None,
        }
    )


@indicators_catalog_router.get("/catalog", response_model=list[IndicatorDefinitionRead])
async def list_indicator_catalog(
    category: str | None = Query(default=None),
    family: str | None = Query(default=None),
    source_provider: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await MarketRepository(session).list_indicator_definitions(
        category=category,
        family=family,
        source_provider=source_provider,
        enabled_only=True,
    )


@indicators_catalog_router.get("/vix/quote", response_model=VixQuoteRead)
async def vix_quote(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    """VIX 现期指数报价。以行情源时间计龄，超过 12 小时仅作历史参考。"""
    return await read_vix_quote()


@indicators_catalog_router.get("/observations", response_model=list[IndicatorObservationRead])
async def list_indicator_observations(
    source_ref: str | None = Query(default=None, description="精确来源序列，如 fred:VIXCLS"),
    indicator_key: str | None = Query(default=None),
    instrument_id: str | None = Query(default=None),
    asset_code: str | None = Query(default=None),
    timeframe: str | None = Query(default=None),
    category: str | None = Query(default=None),
    start_ts: int | None = Query(default=None),
    end_ts: int | None = Query(default=None),
    limit: int = Query(default=100, le=500),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    async def producer() -> list[dict]:
        items = await MarketRepository(session).list_indicator_observations(
            indicator_key=indicator_key,
            instrument_id=instrument_id,
            asset_code=asset_code,
            timeframe=timeframe,
            category=category,
            start_ts=datetime.fromtimestamp(start_ts, tz=timezone.utc) if start_ts else None,
            end_ts=datetime.fromtimestamp(end_ts, tz=timezone.utc) if end_ts else None,
            limit=limit,
            source_ref=source_ref,
        )
        return [
            IndicatorObservationRead.model_validate(item).model_dump(mode="json") for item in items
        ]

    cache_key = (
        "monitoring:observations:"
        f"{indicator_key or '-'}:{instrument_id or '-'}:{asset_code or '-'}:"
        f"{timeframe or '-'}:{category or '-'}:{start_ts or '-'}:{end_ts or '-'}:{limit}:"
        f"{source_ref!r}"
    )
    cached = await shared_query_cache.get_or_set(
        cache_key, settings.shared_query_cache_seconds, producer
    )
    return [IndicatorObservationRead.model_validate(item) for item in cached]


@router.get("/monitoring/dashboard", response_model=MonitoringDashboardRead)
async def get_monitoring_dashboard(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await MonitoringDashboardService(MarketRepository(session)).get_bundle(
        instrument_id, timeframe, allow_refresh=True
    )


@router.post(
    "/monitoring/dashboard/refresh",
    response_model=MonitoringDashboardRead,
    responses={503: {"description": "Refresh failed; the published snapshot remains available"}},
)
async def refresh_monitoring_dashboard(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    session: AsyncSession = Depends(get_db_writer_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    service = MonitoringDashboardService(MarketRepository(session))
    try:
        return await service.refresh_bundle(instrument_id, timeframe)
    except (TimeoutError, SQLAlchemyError) as error:
        # Let the dependency roll back and close the failed writer session.
        raise HTTPException(503, detail="monitoring_refresh_unavailable") from error


@indicators_catalog_router.post("/observations/refresh", response_model=MonitoringSyncResponse)
async def refresh_indicator_observations(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str | None = Query(default=None),
    payload: IndicatorRefreshRequest | None = Body(default=None),
    session: AsyncSession = Depends(get_db_writer_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    if payload is not None:
        instrument_id = payload.instrument_id
        timeframe = payload.timeframe
    service = IndicatorMonitoringService(MarketRepository(session))
    runs = await service.sync_technical(instrument_id=instrument_id, timeframe=timeframe)
    await shared_query_cache.invalidate_prefix("monitoring:observations:")
    await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="monitoring-overview",
            instrument_id=instrument_id,
            timeframe=timeframe,
            reason="refresh_indicators",
            priority=3,
        )
    )
    return MonitoringSyncResponse(
        runs=[
            {
                "run_id": item.run_id,
                "indicator_key": item.indicator_key,
                "rows_written": item.rows_written,
            }
            for item in runs
        ]
    )


@indicators_catalog_router.post("/backfill", response_model=MonitoringSyncResponse)
async def backfill_indicators(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1h"),
    session: AsyncSession = Depends(get_db_writer_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    service = IndicatorMonitoringService(MarketRepository(session))
    runs = await service.sync_technical(instrument_id=instrument_id, timeframe=timeframe)
    await shared_query_cache.invalidate_prefix("monitoring:observations:")
    await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="monitoring-overview",
            instrument_id=instrument_id,
            timeframe=timeframe,
            reason="backfill_indicators",
            priority=3,
        )
    )
    return MonitoringSyncResponse(
        runs=[
            {
                "run_id": item.run_id,
                "indicator_key": item.indicator_key,
                "rows_written": item.rows_written,
            }
            for item in runs
        ]
    )


@indicators_catalog_router.get("/monitoring-policies", response_model=list[MonitoringPolicyRead])
async def list_monitoring_policies(
    category: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await MarketRepository(session).list_monitoring_policies(
        enabled_only=False, category=category
    )


@alerts_router.get("/rules", response_model=list[AlertRuleRead])
async def list_alert_rules(
    category: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await MarketRepository(session).list_alert_rules(enabled_only=False, category=category)


@alerts_router.get("/events", response_model=list[AlertEventRead])
async def list_alert_events(
    status: str | None = Query(default=None),
    severity: str | None = Query(default=None),
    category: str | None = Query(default=None),
    limit: int = Query(default=100, le=500),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await MarketRepository(session).list_alert_events(
        status=status, severity=severity, category=category, limit=limit
    )


@alerts_router.patch("/events/{alert_event_id}/status", response_model=AlertEventRead)
async def update_alert_event_status(
    alert_event_id: str,
    payload: AlertEventStatusUpdate,
    session: AsyncSession = Depends(get_db_writer_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    allowed_statuses = {"open", "acknowledged", "resolved", "suppressed"}
    next_status = payload.status.lower().strip()
    if next_status not in allowed_statuses:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="invalid alert status"
        )
    event = await MarketRepository(session).update_alert_event_status(alert_event_id, next_status)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="alert event not found")
    await shared_query_cache.invalidate_prefix("monitoring:alerts")
    return event


@alerts_router.get("/divergence", response_model=DivergenceSummaryRead)
async def get_divergence_summary(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1h"),
    limit: int = Query(default=220, ge=50, le=400),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    repository = MarketRepository(session)
    candles = await repository.list_candles(
        instrument_id=instrument_id, timeframe=timeframe, limit=limit
    )
    from app.services.divergence import DivergenceService
    from app.services.indicator_matrix import IndicatorMatrixService

    # Reuse the same indicator matrix that AlertsBundleService feeds into
    # its divergence calculation so the standalone endpoint and the
    # alerts bundle never disagree for the same instrument/timeframe.
    indicator_matrix: dict | None = None
    try:
        indicator_matrix = await IndicatorMatrixService(repository).get_matrix(
            instrument_id=instrument_id,
            timeframe=timeframe,
            limit=limit,
            persist_cache=False,
        )
    except SQLAlchemyError:
        raise
    except Exception:
        indicator_matrix = None
    payload = DivergenceService().analyze(
        instrument_id,
        timeframe,
        candles,
        indicator_matrix=indicator_matrix,
    )
    return DivergenceSummaryRead.model_validate(payload)


@alerts_router.get("/bundle", response_model=AlertsBundleRead)
async def get_alerts_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1h"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await AlertsBundleService(MarketRepository(session)).get_bundle(instrument_id, timeframe)


@alerts_router.post(
    "/refresh",
    response_model=AlertsBundleRead,
    description="Queue a background refresh and return the previously published snapshot, if any.",
    responses={503: {"description": "Alert refresh could not be queued"}},
)
async def refresh_alerts_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1h"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    bundle = await AlertsBundleService(MarketRepository(session)).get_bundle(
        instrument_id, timeframe, allow_refresh=False
    )
    try:
        receipt = await precompute_service.enqueue_hint(
            PrecomputeHintRequest(
                current_page="alerts",
                instrument_id=instrument_id,
                timeframe=timeframe,
                reason="alerts_manual_refresh",
                visible=True,
                candidates=["alerts"],
                priority=3,
            )
        )
    except Exception as error:
        raise HTTPException(status_code=503, detail="alerts_refresh_unavailable") from error
    return bundle.model_copy(
        update={
            "refresh_enqueued": receipt.accepted > 0 or receipt.deduped > 0,
            "refresh_task_key": receipt.queued_keys[0] if receipt.queued_keys else None,
        }
    )


@alerts_router.get("/final-decision")
async def get_final_decision(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1h"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    repository = MarketRepository(session)
    bundle = await AlertsBundleService(repository).get_bundle(instrument_id, timeframe)
    if bundle.final_decision:
        return bundle.final_decision
    return await FinalDecisionService(repository).build(instrument_id, timeframe)


@macro_router.get("/calendar", response_model=list[MacroEventCalendarRead])
async def list_macro_calendar(
    event_key: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=100, le=500),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    async def producer() -> list[dict]:
        items = await MarketRepository(session).list_macro_events(
            # Date-only rows can move back into the upcoming window when their
            # verified statement time is added. Filter after that projection.
            event_key=event_key,
            status=None,
            limit=500 if status else limit,
        )
        return [
            MacroEventCalendarRead.model_validate(item).model_dump(mode="json") for item in items
        ]

    cache_key = f"monitoring:macro_calendar:{event_key or '-'}:{status or '-'}:{limit}"
    cached = await shared_query_cache.get_or_set(
        cache_key, settings.macro_calendar_cache_seconds, producer
    )
    from app.services.macro_calendar_display import calendar_display

    projected = calendar_display(cached)
    if status:
        projected = [item for item in projected if item["status"] == status]
    return [MacroEventCalendarRead.model_validate(item) for item in projected[:limit]]


@macro_router.post(
    "/sync",
    response_model=MonitoringSyncResponse,
    responses={503: {"description": "Macro sync failed; the previous snapshot remains available"}},
)
async def sync_macro(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    # T1 / I2 (tech-debt-backlog I2): this endpoint used to run the whole macro
    # batch — provider fetches included — inside a held writer session, while
    # the client (refreshMacro) only waited 20s of the batch's 180s bound.
    # ``run_macro_sync`` prepares every source with no writer held and
    # publishes in short transactions: the batch is bounded
    # (``macro_sync_batch_timeout_seconds``), cancellable (a client disconnect
    # propagates and writes nothing) and every source keeps its previous
    # snapshot on timeout or database failure — mapped to 503 below.
    try:
        runs = await run_macro_sync()
    except (TimeoutError, SQLAlchemyError) as error:
        raise HTTPException(503, detail="macro_sync_unavailable") from error
    await shared_query_cache.invalidate_prefix("monitoring:macro_calendar:")
    await shared_query_cache.invalidate_prefix("monitoring:macro_overview")
    await shared_query_cache.invalidate_prefix("monitoring:observations:")
    await precompute_service.enqueue_hint(
        PrecomputeHintRequest(
            current_page="macro-calendar",
            reason="macro_sync",
            priority=3,
        )
    )
    return MonitoringSyncResponse(
        runs=[
            {
                "run_id": item.run_id,
                "indicator_key": item.indicator_key,
                "rows_written": item.rows_written,
            }
            for item in runs
        ]
    )


@onchain_router.post("/sync", response_model=MonitoringSyncResponse)
async def sync_onchain(
    session: AsyncSession = Depends(get_db_writer_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    service = IndicatorMonitoringService(MarketRepository(session))
    runs = await service.sync_onchain()
    await shared_query_cache.invalidate_prefix("monitoring:observations:")
    return MonitoringSyncResponse(
        runs=[
            {
                "run_id": item.run_id,
                "indicator_key": item.indicator_key,
                "rows_written": item.rows_written,
            }
            for item in runs
        ]
    )


@router.get("/monitoring/decision-brief/history")
async def get_decision_brief_history(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    limit: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
) -> dict[str, Any]:
    """Return recent decision_brief snapshots for review.

    The endpoint is read-only. Snapshots are written by
    ``MonitoringDashboardService.refresh_bundle`` into the
    ``computed_dataset_cache`` table with
    ``dataset_type=monitoring_decision_brief``; the persistence layer is
    a best-effort write, so a missing or partial history is exposed as
    ``items: []`` rather than as a failure.
    """

    from app.services.monitoring_decision_review import (
        count_decision_briefs_for_instrument,
        list_recent_decision_briefs,
    )

    items = await list_recent_decision_briefs(
        session,
        instrument_id=instrument_id,
        timeframe=timeframe,
        limit=limit,
    )
    total = await count_decision_briefs_for_instrument(
        session,
        instrument_id=instrument_id,
        timeframe=timeframe,
    )
    return {
        "instrument_id": instrument_id,
        "timeframe": timeframe,
        "limit": limit,
        "total": total,
        "items": items,
    }


@router.post("/monitoring/risk-evaluate", response_model=RiskEvaluationRead)
async def evaluate_risk(
    payload: RiskEvaluationRequest,
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    candles = await MarketRepository(session).list_candles(
        payload.instrument_id, payload.timeframe, limit=80
    )
    assessment = RiskEngine().assess(
        RiskInput(
            entry_price=payload.entry_price,
            equity=payload.equity,
            leverage=payload.leverage,
            requested_notional=payload.requested_notional,
            current_total_exposure=payload.current_total_exposure,
            liquidation_price=payload.liquidation_price,
            data_quality_ok=payload.data_quality_ok,
            highs=[item.high for item in candles],
            lows=[item.low for item in candles],
            closes=[item.close for item in candles],
        )
    )
    return RiskEvaluationRead(
        recommended_position_notional=assessment.recommended_position_notional,
        recommended_stop_distance=assessment.recommended_stop_distance,
        allowed_to_trade=assessment.allowed_to_trade,
        reasons=assessment.reasons,
        reduce_size=assessment.reduce_size,
        pause_trading=assessment.pause_trading,
    )
