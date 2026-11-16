"""Append-only reading artifacts; no refresh, execution or server JS evaluation."""

from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.repositories.research_archive_lock import ResearchArchiveError
from app.schemas.research_reading import (
    ReadingCaptureRequest,
    ReadingDetail,
    ReadingPage,
    ReadingReceipt,
    ReadingRules,
)
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import current_rules
from app.services.research_readings import ReadingService


def make_reading_router(workbench_dependency):
    router = APIRouter()
    services = WeakKeyDictionary()
    read = require_roles("admin", "trader", "analyst", "viewer")
    write = require_roles("admin", "trader", "analyst")

    def service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = ReadingService(workbench.publications)
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except ReadingError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except ResearchArchiveError as exc:
            raise HTTPException(503, detail=str(exc)) from exc
        except (OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_reading_store_unavailable") from exc
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(422, detail="research_reading_input_invalid") from exc

    @router.get(
        "/reading-rules",
        response_model=ReadingRules,
        description=(
            "Read the current v27 graph (33 modules, reading_v27.js). "
            "All original v26 and earlier module bytes remain replayable."
        ),
    )
    async def rules(_: CurrentUser = Depends(read)):
        return current_rules()

    @router.post(
        "/readings",
        response_model=ReadingReceipt,
        status_code=201,
        description=(
            "Append immutable v27 inputs including registered FOMC policy observations. "
            "Independently reconstruct source cutoffs, prices and typed Chinese interpretation. "
            "Protect selected/latest participation attempts and legacy close-witness facts. "
            "Optional research-capture-envelope-v5 losslessly pools nine evidence fields "
            "around the original v2 dictionary codec; earlier envelopes remain replayable. "
            "Wire limits "
            "remain 450KB/20,000 nodes; expanded work is bounded to 40,000 nodes, "
            "depth 30 and 1MB text. Original unpooled input and older replay remain supported."
        ),
    )
    async def capture(
        request: ReadingCaptureRequest,
        svc: ReadingService = Depends(service),
        user: CurrentUser = Depends(write),
    ):
        return await checked(svc.capture(request, tenant_id=user.tenant_id, actor_id=user.user_id))

    @router.get("/readings", response_model=ReadingPage)
    async def page(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"] = "SPOT",
        cursor: str | None = Query(None, max_length=90),
        limit: int = Query(20, ge=1, le=50),
        svc: ReadingService = Depends(service),
        user: CurrentUser = Depends(read),
    ):
        return await checked(
            svc.page(
                tenant_id=user.tenant_id, asset=asset, product=product, cursor=cursor, limit=limit
            )
        )

    @router.get("/readings/{reading_id}", response_model=ReadingDetail)
    async def detail(
        reading_id: str, svc: ReadingService = Depends(service), user: CurrentUser = Depends(read)
    ):
        return await checked(svc.get(reading_id, user.tenant_id))

    return router
