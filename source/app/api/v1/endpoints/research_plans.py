"""REST plan ledger and version-specific descriptive replay."""

from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_plan import (
    ResearchPlanPage,
    ResearchPlanReplay,
    ResearchPlanRevision,
    ResearchPlanWrite,
    ResearchReplayRequest,
)
from app.services.research_plans import ResearchPlanError, ResearchPlanService
from app.services.research_workbench import ResearchWorkbenchService


def make_plan_router(workbench_dependency):
    router = APIRouter()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")
    services = WeakKeyDictionary()

    async def get_service(workbench: ResearchWorkbenchService = Depends(workbench_dependency)):
        # One bounded replay pool per application workbench, not per request.
        if workbench not in services:
            services[workbench] = ResearchPlanService(workbench.publications)
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except ResearchPlanError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc

    @router.get("/plans", response_model=ResearchPlanPage)
    async def list_plans(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"] = "SPOT",
        cursor: str | None = Query(None, max_length=150),
        limit: int = Query(20, ge=1, le=50),
        service: ResearchPlanService = Depends(get_service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(
            service.list(
                tenant_id=user.tenant_id,
                asset=asset,
                product=product,
                cursor=cursor,
                limit=limit,
            )
        )

    @router.post("/plans", response_model=ResearchPlanRevision, status_code=201)
    async def create_plan(
        request: ResearchPlanWrite,
        service: ResearchPlanService = Depends(get_service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(
            service.write(request, tenant_id=user.tenant_id, actor_id=user.user_id)
        )

    @router.post("/plans/{plan_id}/revisions", response_model=ResearchPlanRevision, status_code=201)
    async def revise_plan(
        plan_id: str,
        request: ResearchPlanWrite,
        service: ResearchPlanService = Depends(get_service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(
            service.write(
                request,
                tenant_id=user.tenant_id,
                actor_id=user.user_id,
                plan_id=plan_id,
            )
        )

    @router.get("/plans/{plan_id}/revisions", response_model=tuple[ResearchPlanRevision, ...])
    async def plan_history(
        plan_id: str,
        service: ResearchPlanService = Depends(get_service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(service.history(plan_id, user.tenant_id))

    @router.get("/plan-revisions/{revision_id}", response_model=ResearchPlanRevision)
    async def read_revision(
        revision_id: str,
        service: ResearchPlanService = Depends(get_service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(service.get(revision_id, user.tenant_id))

    @router.post("/plan-revisions/{revision_id}/replay", response_model=ResearchPlanReplay)
    async def review_revision(
        revision_id: str,
        request: ResearchReplayRequest,
        service: ResearchPlanService = Depends(get_service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(service.replay(revision_id, request, tenant_id=user.tenant_id))

    return router
