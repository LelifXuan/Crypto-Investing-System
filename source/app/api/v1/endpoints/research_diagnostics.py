"""Retrospective registrations only; computed returns are never public write inputs."""

from datetime import datetime
from uuid import UUID
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_diagnostic_registry import (
    REGISTRATION_PATTERN,
    DiagnosticRegistration,
    DiagnosticRegistrationPage,
    DiagnosticRegistrationWrite,
)
from app.services.research_diagnostic_registry import (
    DiagnosticRegistryError,
    DiagnosticRegistryService,
)


def make_diagnostic_router(workbench_dependency, *, service_factory=DiagnosticRegistryService):
    router, services = APIRouter(), WeakKeyDictionary()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")

    async def service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = service_factory(workbench.publications)
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except DiagnosticRegistryError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (ValueError, OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="diagnostic_registration_archive_unavailable") from exc

    @router.post(
        "/historical-diagnostics",
        response_model=DiagnosticRegistration,
        status_code=201,
        summary="Freeze retrospective parameters and actual source receipts; no execution",
    )
    async def register(
        request: DiagnosticRegistrationWrite,
        domain: DiagnosticRegistryService = Depends(service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(
            domain.register(request, tenant_id=user.tenant_id, actor_id=user.user_id)
        )

    @router.get("/historical-diagnostics/{registration_id}", response_model=DiagnosticRegistration)
    async def get(
        registration_id: str = Path(pattern=REGISTRATION_PATTERN),
        as_of: datetime | None = None,
        domain: DiagnosticRegistryService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(domain.get(registration_id, tenant_id=user.tenant_id, as_of=as_of))

    @router.get(
        "/historical-diagnostic-campaigns/{campaign_id}/registrations",
        response_model=DiagnosticRegistrationPage,
    )
    async def history(
        campaign_id: UUID,
        as_of: datetime | None = None,
        limit: int = Query(50, ge=1, le=50),
        cursor: str | None = Query(None, pattern=REGISTRATION_PATTERN),
        snapshot_id: str | None = Query(None, pattern=REGISTRATION_PATTERN),
        domain: DiagnosticRegistryService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(
            domain.history_page(
                campaign_id,
                tenant_id=user.tenant_id,
                as_of=as_of,
                limit=limit,
                cursor=cursor,
                snapshot_id=snapshot_id,
            )
        )

    return router
