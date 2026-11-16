"""Public ETH state context with targeted jobs and read-only historical cutoffs."""

from datetime import datetime
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import require_roles
from app.core.config import settings
from app.schemas.refresh import RefreshReceipt
from app.schemas.research_eth_staking import ETHStakingView, StakingVerification
from app.services.research_eth_staking import ETHStakingService


def make_eth_staking_router(workbench_dependency):
    router, services = APIRouter(), WeakKeyDictionary()
    read_role, write_role = (
        require_roles("admin", "trader", "analyst", "viewer"),
        require_roles("admin", "trader", "analyst"),
    )

    async def get_service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = ETHStakingService(
                workbench.publications.database, workbench.publications.documents
            )
        return services[workbench]

    @router.get(
        "/eth-staking/{asset}",
        response_model=ETHStakingView,
        summary="Read ETH protocol state stocks, not payouts or sell pressure",
    )
    async def read_staking(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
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
            raise HTTPException(422, detail="research_eth_staking_scope_or_clock_invalid") from exc
        except (OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_eth_staking_read_unavailable") from exc

    @router.post("/eth-staking/ETH/refresh", response_model=RefreshReceipt, status_code=202)
    async def refresh_staking(
        workbench=Depends(workbench_dependency), service=Depends(get_service), _=Depends(write_role)
    ):
        if not settings.research_external_reads_enabled:
            raise HTTPException(503, detail="research_external_reads_disabled")
        return service.refresh(workbench.jobs)

    @router.post("/eth-staking-attempts/{attempt_id}/verify", response_model=StakingVerification)
    async def verify_staking(attempt_id: str, service=Depends(get_service), _=Depends(read_role)):
        try:
            result = await service.verify(attempt_id)
        except (ValueError, TypeError, KeyError, OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_eth_staking_archive_unavailable") from exc
        if result is None:
            raise HTTPException(404, detail="research_eth_staking_attempt_not_found")
        return result

    return router
