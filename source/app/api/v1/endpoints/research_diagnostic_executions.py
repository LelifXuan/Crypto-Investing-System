"""Explicit tracked execution; GET reads fixed journal/documents and never starts work."""

from datetime import datetime
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_diagnostic_execution import (
    EXECUTION_PATTERN,
    DiagnosticCandidateDetail,
    DiagnosticCandidatePage,
    DiagnosticExecutionPage,
    DiagnosticExecutionView,
    DiagnosticExecutionWrite,
    DiagnosticReportRead,
)
from app.schemas.research_diagnostic_registry import REGISTRATION_PATTERN
from app.services.research_diagnostic_execution import DiagnosticExecutionService
from app.services.research_diagnostic_registry import (
    DiagnosticRegistryError,
    DiagnosticRegistryService,
)
from app.services.research_diagnostic_result_reader import DiagnosticResultReader


def execution_service(workbench):
    return DiagnosticExecutionService(
        DiagnosticRegistryService(workbench.publications), workbench.jobs
    )


def make_diagnostic_execution_router(workbench_dependency, *, service_factory=execution_service):
    router, services = APIRouter(), WeakKeyDictionary()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")

    async def service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = service_factory(workbench)
        return services[workbench]

    async def reader(domain=Depends(service)):
        return DiagnosticResultReader(domain.registry)

    async def checked(operation):
        try:
            return await operation
        except DiagnosticRegistryError as error:
            raise HTTPException(error.status, detail=str(error)) from error
        except (ValueError, OSError, SQLAlchemyError) as error:
            raise HTTPException(503, detail="diagnostic_execution_archive_unavailable") from error

    @router.post(
        "/historical-diagnostic-executions",
        response_model=DiagnosticExecutionView,
        status_code=202,
        summary="Queue an explicit frozen-source diagnostic; no account or uploaded returns",
    )
    async def start(
        request: DiagnosticExecutionWrite,
        domain=Depends(service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(domain.start(request, tenant_id=user.tenant_id, actor_id=user.user_id))

    @router.get(
        "/historical-diagnostics/{registration_id}/executions",
        response_model=DiagnosticExecutionPage,
    )
    async def history(
        registration_id: str = Path(pattern=REGISTRATION_PATTERN),
        as_of: datetime | None = None,
        limit: int = Query(50, ge=1, le=50),
        cursor: str | None = Query(None, pattern=EXECUTION_PATTERN),
        snapshot_id: str | None = Query(None, pattern=EXECUTION_PATTERN),
        domain=Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(
            domain.history_page(
                registration_id,
                tenant_id=user.tenant_id,
                as_of=as_of,
                limit=limit,
                cursor=cursor,
                snapshot_id=snapshot_id,
            )
        )

    @router.get(
        "/historical-diagnostic-executions/{execution_id}", response_model=DiagnosticExecutionView
    )
    async def get(
        execution_id: str = Path(pattern=EXECUTION_PATTERN),
        domain=Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(domain.get(execution_id, tenant_id=user.tenant_id))

    @router.get(
        "/historical-diagnostic-executions/{execution_id}/report",
        response_model=DiagnosticReportRead,
    )
    async def report(
        execution_id: str = Path(pattern=EXECUTION_PATTERN),
        results=Depends(reader),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(results.report(execution_id, tenant_id=user.tenant_id))

    @router.get(
        "/historical-diagnostic-executions/{execution_id}/candidates",
        response_model=DiagnosticCandidatePage,
    )
    async def candidates(
        execution_id: str = Path(pattern=EXECUTION_PATTERN),
        offset: int = Query(0, ge=0, le=250000),
        limit: int = Query(64, ge=1, le=128),
        results=Depends(reader),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(
            results.candidates(execution_id, tenant_id=user.tenant_id, offset=offset, limit=limit)
        )

    @router.get(
        "/historical-diagnostic-executions/{execution_id}/candidates/{offset}",
        response_model=DiagnosticCandidateDetail,
    )
    async def detail(
        execution_id: str = Path(pattern=EXECUTION_PATTERN),
        offset: int = Path(ge=0, le=249999),
        results=Depends(reader),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(results.detail(execution_id, offset, tenant_id=user.tenant_id))

    return router
