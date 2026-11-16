from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    CurrentUser,
    get_db_session,
    require_roles,
)
from app.core.db import db_manager
from app.core.timeframes import normalize_timeframe_for_cache
from app.repositories.market_repository import MarketRepository
from app.schemas.market import (
    AnalysisBundleRead,
    AnalysisInputUnavailableRead,
    PrecomputeHintRequest,
)
from app.services.analysis_bundle import AnalysisBundleService
from app.services.analysis_reference_contract import AnalysisInputUnavailable
from app.services.precompute import precompute_service

router = APIRouter(prefix="/analysis", tags=["analysis"])


@router.get("/bundle", response_model=AnalysisBundleRead)
async def get_analysis_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    view_window: str = Query(default="default"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    normalized_timeframe = normalize_timeframe_for_cache(timeframe)
    bundle = await AnalysisBundleService(MarketRepository(session)).get_bundle(
        instrument_id, normalized_timeframe, view_window
    )
    if bundle.cache_state in {"missing", "stale", "error", "updating"} or (
        bundle.freshness_state in {"due", "expired", "missing"}
    ):
        queued = await precompute_service.enqueue_hint(
            PrecomputeHintRequest(
                current_page="analysis",
                instrument_id=instrument_id,
                timeframe=normalized_timeframe,
                view_window=view_window,
                reason="analysis_bundle_read_refresh",
                visible=True,
                candidates=["analysis"],
                priority=3,
            )
        )
        bundle.refresh_enqueued = queued.accepted > 0 or queued.deduped > 0
        bundle.refresh_task_key = queued.queued_keys[0] if queued.queued_keys else None
    return bundle


@router.post(
    "/refresh",
    response_model=AnalysisBundleRead,
    responses={
        503: {
            "model": AnalysisInputUnavailableRead,
            "description": "No verified closed input; published LKG is retained.",
        }
    },
)
async def refresh_analysis_bundle(
    instrument_id: str = Query(default="btc-usdt-perp"),
    timeframe: str = Query(default="1d"),
    view_window: str = Query(default="default"),
    session: AsyncSession = Depends(get_db_session),
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst")),
):
    normalized_timeframe = normalize_timeframe_for_cache(timeframe)
    try:
        prepared = await AnalysisBundleService(MarketRepository(session)).prepare_inputs(
            instrument_id, normalized_timeframe, view_window
        )
        # Release the read transaction before entering a new writer transaction.
        await session.rollback()
        async with db_manager.writer_session() as writer:
            return await AnalysisBundleService(MarketRepository(writer)).refresh_bundle(
                instrument_id,
                normalized_timeframe,
                view_window,
                sync_inputs=True,
                prepared_inputs=prepared,
            )
    except AnalysisInputUnavailable as error:
        return JSONResponse(
            status_code=503,
            content=AnalysisInputUnavailableRead(
                code=error.code, message="尚无可核验的已收盘K线，保留上次分析。"
            ).model_dump(),
        )
