"""Explicit box observation writes; listing and evolution never create facts/jobs."""

from datetime import datetime
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_compression_episode import (
    EPISODE_PATTERN,
    CompressionEpisodeEvolution,
    CompressionEpisodePage,
    CompressionEpisodeReceipt,
    CompressionEpisodeWrite,
    ResearchCompressionEpisode,
)
from app.services.research_compression_episode_reader import (
    CompressionEpisodeError,
    CompressionEpisodeService,
)


def make_compression_episode_router(get_workbench):
    router = APIRouter()
    services = WeakKeyDictionary()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")

    async def service(workbench=Depends(get_workbench)):
        if workbench not in services:
            services[workbench] = CompressionEpisodeService(workbench.publications)
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except CompressionEpisodeError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (ValueError, TypeError, OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_compression_episode_unavailable") from exc

    @router.post(
        "/compression-episodes",
        response_model=CompressionEpisodeReceipt,
        status_code=201,
        responses={
            200: {"model": CompressionEpisodeReceipt, "description": "Existing immutable receipt"}
        },
        summary="Explicitly record a tenant-scoped frozen compression observation",
        description=(
            "Append-only idempotency by tenant/price root/terms. The server derives prices. "
            "Bounds freeze at the actual writer acceptance clock. Monitoring uses the first "
            "full UTC bar at/after that clock. No order, direction score or permission change."
        ),
    )
    async def create(
        request: CompressionEpisodeWrite,
        response: Response,
        reader: CompressionEpisodeService = Depends(service),
        user: CurrentUser = Depends(write_role),
    ):
        result = await checked(
            reader.write(request, tenant_id=user.tenant_id, actor_id=user.user_id)
        )
        if not result.created:
            response.status_code = 200
        return result

    @router.get(
        "/compression-episodes",
        response_model=CompressionEpisodePage,
        summary="List known frozen observations without writes or refresh",
    )
    async def listing(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        timeframe: Literal["4h", "1d"],
        as_of: datetime = Query(),
        limit: int = Query(20, ge=1, le=20),
        cursor: str | None = Query(None, max_length=220),
        reader: CompressionEpisodeService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(
            reader.list(
                tenant_id=user.tenant_id,
                asset=asset,
                product=product,
                timeframe=timeframe,
                as_of=as_of,
                limit=limit,
                cursor=cursor,
            )
        )

    @router.get(
        "/compression-episodes/{episode_id}",
        response_model=ResearchCompressionEpisode,
        summary="Read one immutable observation at an explicit knowledge cutoff",
    )
    async def detail(
        episode_id: str = Path(pattern=EPISODE_PATTERN),
        as_of: datetime = Query(),
        reader: CompressionEpisodeService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(reader.get(episode_id, tenant_id=user.tenant_id, as_of=as_of))

    @router.get(
        "/compression-episodes/{episode_id}/evolution",
        response_model=CompressionEpisodeEvolution,
        summary="Read price replay against original frozen bounds; no fact writes",
        description=(
            "Replay uses complete bars after the real record clock. Source revisions and "
            "missing coverage are explicit. Intrabar order, fills and profit are unknown; "
            "historical price actions are not contemporaneously observed system signals."
        ),
    )
    async def evolution(
        episode_id: str = Path(pattern=EPISODE_PATTERN),
        as_of: datetime = Query(),
        current_snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
        reader: CompressionEpisodeService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(
            reader.evolve(
                episode_id,
                tenant_id=user.tenant_id,
                as_of=as_of,
                current_snapshot_id=current_snapshot_id,
            )
        )

    return router
