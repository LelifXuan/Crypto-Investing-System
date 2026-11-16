"""Explicit prospective opportunity registration; all reads are local and immutable."""

from datetime import datetime
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_experiment_opportunity import (
    OPPORTUNITY_ID,
    REGISTRATION_ID,
    ExperimentOpportunityPage,
    ExperimentOpportunityRecord,
    ExperimentOpportunityWrite,
)
from app.services.research_experiment_opportunities import ResearchExperimentOpportunityService
from app.services.research_experiments import ResearchExperimentError
from app.services.research_strategies import ResearchStrategyError, ResearchStrategyService


def make_experiment_opportunity_router(workbench_dependency, *, service_factory=None):
    router, services = APIRouter(), WeakKeyDictionary()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")

    async def service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = (
                service_factory(workbench)
                if service_factory
                else ResearchExperimentOpportunityService(
                    ResearchStrategyService(workbench.publications)
                )
            )
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except (ResearchExperimentError, ResearchStrategyError) as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (SQLAlchemyError, ValueError, OSError) as exc:
            raise HTTPException(503, detail="experiment_opportunity_archive_unavailable") from exc

    @router.post(
        "/experiment-opportunities", response_model=ExperimentOpportunityRecord, status_code=201
    )
    async def register(
        request: ExperimentOpportunityWrite,
        domain: ResearchExperimentOpportunityService = Depends(service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(
            domain.register(request, tenant_id=user.tenant_id, actor_id=user.user_id)
        )

    @router.get(
        "/experiment-opportunities/{opportunity_id}", response_model=ExperimentOpportunityRecord
    )
    async def get(
        opportunity_id: str = Path(pattern=OPPORTUNITY_ID),
        as_of: datetime | None = None,
        domain: ResearchExperimentOpportunityService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(domain.get(opportunity_id, tenant_id=user.tenant_id, as_of=as_of))

    @router.get(
        "/experiments/{registration_id}/opportunities", response_model=ExperimentOpportunityPage
    )
    async def history(
        registration_id: str = Path(pattern=REGISTRATION_ID),
        as_of: datetime | None = None,
        limit: int = Query(50, ge=1, le=50),
        cursor: str | None = Query(None, pattern=OPPORTUNITY_ID),
        snapshot_id: str | None = Query(None, pattern=OPPORTUNITY_ID),
        domain: ResearchExperimentOpportunityService = Depends(service),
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

    return router
