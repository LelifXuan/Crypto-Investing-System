"""Experiment registry only; clients cannot upload claimed outcomes or net returns."""

from datetime import datetime
from uuid import UUID
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_strategy_experiment import (
    ExperimentHistoryPage,
    ExperimentRecord,
    OpportunityExperimentWrite,
)
from app.services.research_experiments import (
    ResearchExperimentError,
    ResearchExperimentService,
)

IDENTITY = r"^research-experiment:[0-9a-f]{64}$"


def make_experiment_router(workbench_dependency, *, service_factory=ResearchExperimentService):
    router, services = APIRouter(), WeakKeyDictionary()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")

    async def service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = service_factory(workbench.publications.database)
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except ResearchExperimentError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (SQLAlchemyError, ValueError, OSError) as exc:
            raise HTTPException(503, detail="experiment_archive_or_contract_unavailable") from exc

    @router.post("/experiments", response_model=ExperimentRecord, status_code=201)
    async def register(
        request: OpportunityExperimentWrite,
        domain: ResearchExperimentService = Depends(service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(
            domain.register(request, tenant_id=user.tenant_id, actor_id=user.user_id)
        )

    @router.get("/experiments/{registration_id}", response_model=ExperimentRecord)
    async def get(
        registration_id: str = Path(pattern=IDENTITY),
        as_of: datetime | None = None,
        domain: ResearchExperimentService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(domain.get(registration_id, tenant_id=user.tenant_id, as_of=as_of))

    @router.get(
        "/experiment-campaigns/{campaign_id}/registrations",
        response_model=ExperimentHistoryPage,
    )
    async def history(
        campaign_id: UUID,
        as_of: datetime | None = None,
        cursor: str | None = Query(None, pattern=IDENTITY),
        snapshot_id: str | None = Query(None, pattern=IDENTITY),
        limit: int = Query(50, ge=1, le=50),
        domain: ResearchExperimentService = Depends(service),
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
