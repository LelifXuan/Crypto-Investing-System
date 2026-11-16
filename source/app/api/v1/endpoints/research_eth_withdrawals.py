"""Public ETH state context with targeted jobs and read-only historical cutoffs."""

from datetime import datetime
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import require_roles
from app.core.config import settings
from app.schemas.research_eth_withdrawals import (
    ETHWithdrawalView,
    WithdrawalRefreshResponse,
    WithdrawalVerification,
)
from app.services.research_eth_withdrawals import ETHWithdrawalService


def make_eth_withdrawal_router(workbench_dependency):
    router, services = APIRouter(), WeakKeyDictionary()
    read_role, write_role = (
        require_roles("admin", "trader", "analyst", "viewer"),
        require_roles("admin", "trader", "analyst"),
    )

    async def get_service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = ETHWithdrawalService(
                workbench.publications.database, workbench.publications.documents
            )
        return services[workbench]

    @router.get(
        "/eth-withdrawals/{asset}",
        response_model=ETHWithdrawalView,
        summary="Read complete ETH execution-credit windows without inferring sales",
    )
    async def read_withdrawals(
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
            raise HTTPException(
                422, detail="research_eth_withdrawals_scope_or_clock_invalid"
            ) from exc
        except (OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_eth_withdrawals_read_unavailable") from exc

    @router.post(
        "/eth-withdrawals/ETH/refresh",
        response_model=WithdrawalRefreshResponse,
        status_code=202,
        responses={200: {"model": WithdrawalRefreshResponse}},
    )
    async def refresh_withdrawals(
        response: Response,
        workbench=Depends(workbench_dependency),
        service=Depends(get_service),
        _=Depends(write_role),
    ):
        if not settings.research_external_reads_enabled:
            raise HTTPException(503, detail="research_external_reads_disabled")
        view = await service.view("ETH", workbench.jobs, allow_refresh=True)
        job = workbench.jobs.status(view.refresh_job_id) if view.refresh_job_id else None
        status = "queued" if job else "current" if view.status == "ready" else "backoff"
        if job is None:
            response.status_code = 200
        return WithdrawalRefreshResponse(
            status=status, target_window_end=view.target_window_end, job=job
        )

    @router.post(
        "/eth-withdrawals-attempts/{attempt_id}/verify", response_model=WithdrawalVerification
    )
    async def verify_withdrawals(
        attempt_id: str, service=Depends(get_service), _=Depends(read_role)
    ):
        try:
            result = await service.verify(attempt_id)
        except (ValueError, TypeError, KeyError, OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_eth_withdrawals_archive_unavailable") from exc
        if result is None:
            raise HTTPException(404, detail="research_eth_withdrawals_attempt_not_found")
        return result

    return router
