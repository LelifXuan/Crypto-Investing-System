"""Reference pages consume canonical research evidence without starting collection."""

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_reference import ResearchReferenceView
from app.schemas.research_reference_evolution import ResearchReferenceEvolutionView
from app.services.research_reference import ResearchReferenceService
from app.services.research_reference_evolution import ResearchReferenceEvolutionService


def make_reference_router(get_workbench):
    router = APIRouter()
    reads = asyncio.Semaphore(2)

    @router.get(
        "/reference-divergence/{asset}",
        response_model=ResearchReferenceView,
        summary="Read canonical published divergence inputs without network, jobs or writes",
    )
    async def reference_divergence(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchReferenceView:
        async with reads:
            return await ResearchReferenceService(workbench).read(asset=asset, product=product)

    @router.get(
        "/reference-divergence-evolution/{asset}",
        response_model=ResearchReferenceEvolutionView,
        summary="Read v24 same-market weekly contacts and published-pair evolution; no refresh",
    )
    async def reference_evolution(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchReferenceEvolutionView:
        async with reads:
            return await ResearchReferenceEvolutionService(workbench).read(
                asset=asset, product=product
            )

    return router
