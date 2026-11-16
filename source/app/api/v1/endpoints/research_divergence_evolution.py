"""Causal weekly references and historical changes from explicit research roots."""

import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_divergence_evolution import ResearchDivergenceEvolution
from app.services.research_divergence_evolution import ResearchDivergenceEvolutionService
from app.services.research_divergence_reader import ResearchDivergenceError


def make_divergence_evolution_router(get_workbench):
    router = APIRouter()
    projections = asyncio.Semaphore(2)

    @router.get(
        "/divergence-evolution/{asset}",
        response_model=ResearchDivergenceEvolution,
        summary="Read causal weekly contacts and known-prior divergence changes without refresh",
    )
    async def get_evolution(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        as_of: datetime = Query(),
        four_hour_snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
        day_snapshot_id: str | None = Query(None, pattern=r"^research-price:[0-9a-f]{64}$"),
        limit: int = Query(12, ge=1, le=24),
        expiry_bars: int = Query(12, ge=1, le=120),
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchDivergenceEvolution:
        try:
            async with projections:
                return await ResearchDivergenceEvolutionService(workbench.publications).read(
                    asset=asset,
                    product=product,
                    as_of=as_of,
                    four_hour_snapshot_id=four_hour_snapshot_id,
                    day_snapshot_id=day_snapshot_id,
                    limit=limit,
                    expiry_bars=expiry_bars,
                )
        except ResearchDivergenceError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except ValueError as exc:
            if str(exc) == "received_at must have a timezone":
                raise HTTPException(
                    422, detail="research_divergence_evolution_aware_cutoff_required"
                ) from exc
            raise HTTPException(503, detail="research_divergence_evolution_unavailable") from exc
        except (SQLAlchemyError, TypeError, OSError) as exc:
            raise HTTPException(
                503, detail="research_divergence_evolution_store_unavailable"
            ) from exc

    return router
