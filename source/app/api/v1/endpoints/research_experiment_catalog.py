"""Experiment directory GET is read-only; historical adoption is an explicit POST."""

from datetime import datetime
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_experiment_catalog import (
    CATALOG_ID,
    ExperimentCatalogPage,
    ExperimentCatalogSyncReceipt,
    ExperimentCatalogSyncWrite,
)
from app.services.research_experiment_catalog import ResearchExperimentCatalogService
from app.services.research_experiments import ResearchExperimentError


def make_experiment_catalog_router(workbench_dependency, *, service_factory=None):
    router, services = APIRouter(), WeakKeyDictionary()
    read = require_roles("admin", "trader", "analyst", "viewer")
    write = require_roles("admin", "trader", "analyst")

    async def domain(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = (
                service_factory(workbench)
                if service_factory
                else (ResearchExperimentCatalogService(workbench.publications.database))
            )
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except ResearchExperimentError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (SQLAlchemyError, ValueError, OSError) as exc:
            raise HTTPException(503, detail="experiment_catalog_unavailable") from exc

    @router.get("/experiment-catalog", response_model=ExperimentCatalogPage)
    async def catalog(
        as_of: datetime | None = None,
        limit: int = Query(50, ge=1, le=50),
        cursor: str | None = Query(None, pattern=CATALOG_ID),
        snapshot_id: str | None = Query(None, pattern=CATALOG_ID),
        service=Depends(domain),
        user: CurrentUser = Depends(read),
    ):
        return await checked(
            service.page(
                tenant_id=user.tenant_id,
                as_of=as_of,
                limit=limit,
                cursor=cursor,
                snapshot_id=snapshot_id,
            )
        )

    @router.post(
        "/experiment-catalog/sync", response_model=ExperimentCatalogSyncReceipt, status_code=201
    )
    async def sync(
        request: ExperimentCatalogSyncWrite,
        service=Depends(domain),
        user: CurrentUser = Depends(write),
    ):
        return await checked(service.sync(request, tenant_id=user.tenant_id, actor_id=user.user_id))

    return router
