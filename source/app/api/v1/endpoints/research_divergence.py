"""Read causal divergence geometry from explicit immutable publications."""

import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_divergence import ResearchDivergenceContext, ResearchDivergenceTrace
from app.services.research_divergence import divergence_trace
from app.services.research_divergence_reader import (
    ResearchDivergenceError,
    ResearchDivergenceService,
)


def make_divergence_router(get_workbench):
    router = APIRouter()
    projections = asyncio.Semaphore(2)

    @router.get("/divergence-series/{asset}", response_model=ResearchDivergenceTrace)
    async def get_divergence_series(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        timeframe: Literal["4h", "1d"],
        as_of: datetime = Query(),
        snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
        limit: int = Query(120, ge=1, le=480),
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchDivergenceTrace:
        from datetime import timezone

        from app.schemas.research import ResearchHistory

        try:
            if as_of.tzinfo is None or as_of.utcoffset() is None:
                raise ResearchDivergenceError("research_divergence_cutoff_not_known")
            cutoff = ResearchHistory.aware_utc(as_of)
            if cutoff > datetime.now(timezone.utc):
                raise ResearchDivergenceError("research_divergence_cutoff_not_known")
            async with projections:
                snapshot = await workbench.publications.snapshot(snapshot_id, as_of=cutoff)
                if snapshot is None:
                    raise ResearchDivergenceError("research_divergence_price_not_known", 404)
                series = snapshot.analysis.series
                if (series.asset, series.product, series.timeframe) != (asset, product, timeframe):
                    raise ResearchDivergenceError("research_divergence_price_scope_mismatch")
                history = await workbench.publications.history(snapshot)
                return await asyncio.to_thread(divergence_trace, snapshot, history, limit=limit)
        except ResearchDivergenceError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (ValueError, TypeError, OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_divergence_trace_unavailable") from exc

    @router.get(
        "/divergence-context/{asset}",
        response_model=ResearchDivergenceContext,
        summary="Read paired DIF, histogram and RSI observations at an explicit known cutoff",
    )
    async def get_divergence_context(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        as_of: datetime = Query(),
        four_hour_snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
        day_snapshot_id: str | None = Query(None, pattern=r"^research-price:[0-9a-f]{64}$"),
        limit: int = Query(12, ge=1, le=24),
        expiry_bars: int = Query(12, ge=1, le=120),
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchDivergenceContext:
        try:
            async with projections:
                return await ResearchDivergenceService(workbench.publications).read(
                    asset=asset,
                    product=product,
                    as_of=as_of,
                    four_hour_snapshot_id=four_hour_snapshot_id,
                    day_snapshot_id=day_snapshot_id,
                    limit=limit,
                    expiry_bars=expiry_bars,
                )
        except ResearchDivergenceError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, detail="research_divergence_store_unavailable") from exc

    return router
