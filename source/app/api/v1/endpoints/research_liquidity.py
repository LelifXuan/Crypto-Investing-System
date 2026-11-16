"""Selected-market public liquidity; historical reads never enqueue collection."""

from datetime import datetime
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import require_roles
from app.core.config import settings
from app.schemas.refresh import RefreshReceipt
from app.schemas.research_liquidity import (
    LiquidityMarket,
    LiquidityVerification,
    ResearchLiquidityView,
)
from app.services.research_liquidity import ResearchLiquidityService


def make_liquidity_router(workbench_dependency):
    router = APIRouter()
    services = WeakKeyDictionary()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")

    async def get_service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = ResearchLiquidityService(
                workbench.publications.database, workbench.publications.documents
            )
        return services[workbench]

    @router.get("/liquidity/{asset}", response_model=ResearchLiquidityView)
    async def get_liquidity(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"] = "SPOT",
        as_of: datetime | None = None,
        workbench=Depends(workbench_dependency),
        service=Depends(get_service),
        _=Depends(read_role),
    ):
        try:
            return await service.view(
                LiquidityMarket(asset=asset, product=product),
                workbench.jobs,
                allow_refresh=settings.research_external_reads_enabled,
                as_of=as_of,
            )
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, detail="research_liquidity_scope_or_clock_invalid") from exc
        except (OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_liquidity_read_unavailable") from exc

    @router.post("/liquidity/{asset}/refresh", response_model=RefreshReceipt, status_code=202)
    async def refresh_liquidity(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"] = "SPOT",
        workbench=Depends(workbench_dependency),
        service=Depends(get_service),
        _=Depends(write_role),
    ):
        if not settings.research_external_reads_enabled:
            raise HTTPException(503, detail="research_external_reads_disabled")
        return service.refresh(LiquidityMarket(asset=asset, product=product), workbench.jobs)

    @router.post("/liquidity-attempts/{attempt_id}/verify", response_model=LiquidityVerification)
    async def verify_liquidity(attempt_id: str, service=Depends(get_service), _=Depends(read_role)):
        try:
            result = await service.verify(attempt_id)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(503, detail="research_liquidity_archive_unavailable") from exc
        if result is None:
            raise HTTPException(404, detail="research_liquidity_attempt_not_found")
        return result

    return router
