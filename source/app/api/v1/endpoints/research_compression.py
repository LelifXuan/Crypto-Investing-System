"""Published OHLCV diagnostics; no refresh, network, job or fact writes."""

import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_compression import ResearchCompressionContext
from app.services.research_compression_reader import (
    ResearchCompressionError,
    ResearchCompressionService,
)


def make_compression_router(get_workbench):
    router = APIRouter()
    projections = asyncio.Semaphore(2)

    @router.get(
        "/compression/{asset}",
        response_model=ResearchCompressionContext,
        summary="Read fixed-root 7/14/28-day compression, historical ranks and equal-window volume",
        description=(
            "Read only published OKX OHLCV at an explicit UTC knowledge cutoff. "
            "Price references exclude the current point and expose rolling-window coverage; "
            "they are not independent episodes or future probabilities. Volume uses the median "
            "of complete non-overlapping equal windows before the current window start. "
            "SWAP volume is contracts; quote volume is USDT. Native 4H and daily cutoffs are "
            "preserved with a separate 4H projection at daily close. No external calls, refresh "
            "jobs, fact writes, direction, score or permission changes."
        ),
    )
    async def get_compression(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        as_of: datetime = Query(),
        four_hour_snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
        day_snapshot_id: str | None = Query(None, pattern=r"^research-price:[0-9a-f]{64}$"),
        window_days: int = Query(14, ge=7, le=28, json_schema_extra={"enum": [7, 14, 28]}),
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchCompressionContext:
        try:
            async with projections:
                return await ResearchCompressionService(workbench.publications).read(
                    asset=asset,
                    product=product,
                    as_of=as_of,
                    four_hour_snapshot_id=four_hour_snapshot_id,
                    day_snapshot_id=day_snapshot_id,
                    window_days=window_days,
                )
        except ResearchCompressionError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (ValueError, TypeError, OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_compression_unavailable") from exc

    return router
