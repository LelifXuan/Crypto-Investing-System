"""Compact published structures, with tracked background cold-read repair."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research import ResearchSeries
from app.schemas.research_structure_view import ResearchStructureView
from app.services.research_structure_workbench import ResearchStructureError


def make_structure_router(get_workbench):
    router = APIRouter()

    @router.get(
        "/structure/{asset}",
        response_model=ResearchStructureView,
        summary="Read compact published multi-level evidence; cold reads track a deduplicated job",
    )
    async def get_structure(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        timeframe: Literal["4h", "1d"],
        price_snapshot_id: str | None = Query(None, pattern=r"^research-price:[0-9a-f]{64}$"),
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchStructureView:
        try:
            return await workbench.structures.read(
                ResearchSeries(asset=asset, product=product, timeframe=timeframe),
                expected_price_snapshot_id=price_snapshot_id,
            )
        except ResearchStructureError as error:
            raise HTTPException(error.status, detail=error.code) from error
        except (ValueError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="research_structure_store_unavailable") from error

    return router
