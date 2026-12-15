from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import CurrentUser, require_roles
from app.core.config import settings
from app.schemas.market import (
    PrecomputeHintRequest,
    PrecomputeHintResponse,
    PrecomputeStatusRead,
    PrecomputeTaskRead,
)
from app.services.precompute import precompute_service

router = APIRouter(prefix="/precompute", tags=["precompute"])


@router.post("/hint", response_model=PrecomputeHintResponse)
async def queue_precompute_hint(
    payload: PrecomputeHintRequest,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await precompute_service.enqueue_hint(payload)


@router.get("/status", response_model=PrecomputeStatusRead)
async def get_precompute_status(
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    return await precompute_service.status()


@router.get("/tasks/{task_key}", response_model=PrecomputeTaskRead)
async def get_precompute_task_status(
    task_key: str,
    wait_ms: Annotated[
        int,
        Query(
            ge=0,
            le=1500,
            description="Wait up to this many milliseconds for an active local task. "
            "Unknown or terminal tasks and authenticated multi-user sessions return immediately.",
        ),
    ] = 0,
    _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
):
    # Multi-user role checks hold a database connection until response teardown.
    # Never make a worker compete with its readers for the last connection.
    return await precompute_service.task_status(
        task_key, wait_ms=wait_ms if settings.single_user_mode else 0
    )
