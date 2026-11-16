"""Explicit fitted-model provenance reads; never schedules collection or writes."""

import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_classic_models import ResearchClassicModelComparison
from app.services.research_classic_models import ClassicModelError, ResearchClassicModelService


def make_classic_model_router(get_workbench):
    router = APIRouter()
    limit = asyncio.Semaphore(3)

    @router.get(
        "/classic-models/{asset}",
        response_model=ResearchClassicModelComparison,
        summary="Read actual fitted anchors and compare explicit known-time model publications",
    )
    async def get_classic_models(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        timeframe: Literal["4h", "1d"],
        snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
        as_of: datetime = Query(),
        previous_snapshot_id: str | None = Query(None, pattern=r"^research-price:[0-9a-f]{64}$"),
        previous_as_of: datetime | None = Query(None),
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchClassicModelComparison:
        try:
            async with limit:
                return await ResearchClassicModelService(workbench.publications).read(
                    asset=asset,
                    product=product,
                    timeframe=timeframe,
                    snapshot_id=snapshot_id,
                    as_of=as_of,
                    previous_snapshot_id=previous_snapshot_id,
                    previous_as_of=previous_as_of,
                )
        except ClassicModelError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, detail="research_classic_model_store_unavailable") from exc

    return router
