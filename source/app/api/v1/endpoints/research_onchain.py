"""Targeted chain evidence jobs and strictly read-only known-time views."""

from datetime import datetime
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import require_roles
from app.core.config import settings
from app.schemas.refresh import RefreshReceipt
from app.schemas.research_onchain import OnchainAsset, OnchainVerification, ResearchOnchainView
from app.services.research_onchain import ResearchOnchainService


def make_onchain_router(workbench_dependency):
    router, services = APIRouter(), WeakKeyDictionary()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")

    async def get_service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = ResearchOnchainService(
                workbench.publications.database, workbench.publications.documents
            )
        return services[workbench]

    @router.get(
        "/onchain/{asset}",
        response_model=ResearchOnchainView,
        summary="Read asset-chain transfer context, not investor flows or trading authority",
    )
    async def read_onchain(
        asset: OnchainAsset,
        as_of: datetime | None = None,
        workbench=Depends(workbench_dependency),
        service=Depends(get_service),
        _=Depends(read_role),
    ):
        try:
            return await service.view(
                asset,
                workbench.jobs,
                as_of=as_of,
                allow_refresh=settings.research_external_reads_enabled,
            )
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, detail="research_onchain_scope_or_clock_invalid") from exc
        except (OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_onchain_read_unavailable") from exc

    @router.post("/onchain/{asset}/refresh", response_model=RefreshReceipt, status_code=202)
    async def refresh_onchain(
        asset: Literal["BTC", "ETH"],
        workbench=Depends(workbench_dependency),
        service=Depends(get_service),
        _=Depends(write_role),
    ):
        if not settings.research_external_reads_enabled:
            raise HTTPException(503, detail="research_external_reads_disabled")
        return service.refresh(asset, workbench.jobs)

    @router.post("/onchain-attempts/{attempt_id}/verify", response_model=OnchainVerification)
    async def verify_onchain(attempt_id: str, service=Depends(get_service), _=Depends(read_role)):
        try:
            result = await service.verify(attempt_id)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise HTTPException(503, detail="research_onchain_archive_unavailable") from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, detail="research_onchain_read_unavailable") from exc
        if result is None:
            raise HTTPException(404, detail="research_onchain_attempt_not_found")
        return result

    return router
