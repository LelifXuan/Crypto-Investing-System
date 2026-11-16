"""Research proposal/registry/scenario REST; never submit actual orders or fills."""

from datetime import datetime
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_opportunity import ResearchOpportunityProposal, ResearchOpportunityTerms
from app.schemas.research_strategy import (
    REVISION_PATTERN,
    STRATEGY_PATTERN,
    ResearchStrategyClose,
    ResearchStrategyPage,
    ResearchStrategyProposal,
    ResearchStrategyReplay,
    ResearchStrategyReplayRequest,
    ResearchStrategyRevision,
    ResearchStrategyTerms,
    ResearchStrategyWrite,
)
from app.schemas.research_strategy_instrument import (
    StrategyInstrumentProjection,
    StrategyInstrumentRequest,
)
from app.schemas.research_strategy_lookup import (
    StrategyInstrumentDiscovery,
    StrategyInstrumentLookup,
)
from app.services.research_strategies import ResearchStrategyError, ResearchStrategyService
from app.services.research_strategy_instrument import read_strategy_instrument
from app.services.research_strategy_lookup import lookup_strategy_instrument


def make_strategy_router(workbench_dependency, *, service_factory=ResearchStrategyService):
    router = APIRouter()
    read_role = require_roles("admin", "trader", "analyst", "viewer")
    write_role = require_roles("admin", "trader", "analyst")
    services = WeakKeyDictionary()

    async def service(workbench=Depends(workbench_dependency)):
        if workbench not in services:
            services[workbench] = service_factory(workbench.publications)
        return services[workbench]

    async def checked(operation):
        try:
            return await operation
        except ResearchStrategyError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (SQLAlchemyError, ValueError, OSError) as exc:
            raise HTTPException(503, detail="strategy_archive_or_contract_unavailable") from exc

    @router.post(
        "/strategy-instrument",
        response_model=StrategyInstrumentProjection,
        summary="Verify an existing catalog receipt without network or writes",
    )
    async def instrument(
        request: StrategyInstrumentRequest,
        domain: ResearchStrategyService = Depends(service),
        _: CurrentUser = Depends(read_role),
    ):
        return await checked(
            read_strategy_instrument(domain.publications, request, now=domain.cutoff())
        )

    @router.post(
        "/strategy-instrument/lookup",
        response_model=StrategyInstrumentDiscovery,
        summary="Resolve catalog citations from explicit known receipts; no network or writes",
    )
    async def lookup_instrument(
        request: StrategyInstrumentLookup,
        domain: ResearchStrategyService = Depends(service),
        _: CurrentUser = Depends(read_role),
    ):
        return await checked(
            lookup_strategy_instrument(domain.publications, request, now=domain.cutoff())
        )

    @router.post(
        "/strategy-proposals",
        response_model=ResearchStrategyProposal | ResearchOpportunityProposal,
        summary="Compute explicit research terms from archived roots; no registration or orders",
    )
    async def preview(
        terms: ResearchStrategyTerms | ResearchOpportunityTerms,
        domain: ResearchStrategyService = Depends(service),
        _: CurrentUser = Depends(read_role),
    ):
        return await checked(domain.preview(terms))

    @router.post(
        "/strategies",
        response_model=ResearchStrategyRevision,
        status_code=201,
        summary="Append one immutable research contract; no order authority",
    )
    async def register(
        request: ResearchStrategyWrite,
        domain: ResearchStrategyService = Depends(service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(domain.write(request, tenant_id=user.tenant_id, actor_id=user.user_id))

    @router.post(
        "/strategies/{strategy_id}/revisions",
        response_model=ResearchStrategyRevision,
        status_code=201,
    )
    async def revise(
        request: ResearchStrategyWrite,
        strategy_id: str = Path(pattern=STRATEGY_PATTERN),
        domain: ResearchStrategyService = Depends(service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(
            domain.write(
                request, tenant_id=user.tenant_id, actor_id=user.user_id, strategy_id=strategy_id
            )
        )

    @router.post(
        "/strategies/{strategy_id}/close",
        response_model=ResearchStrategyRevision,
        status_code=201,
        summary="End new-entry eligibility; closing a contract is not a fill",
    )
    async def close(
        request: ResearchStrategyClose,
        strategy_id: str = Path(pattern=STRATEGY_PATTERN),
        domain: ResearchStrategyService = Depends(service),
        user: CurrentUser = Depends(write_role),
    ):
        return await checked(
            domain.write(
                request, tenant_id=user.tenant_id, actor_id=user.user_id, strategy_id=strategy_id
            )
        )

    @router.get("/strategies", response_model=ResearchStrategyPage)
    async def list_strategies(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"] = "SPOT",
        timeframe: Literal["4h", "1d"] = "4h",
        as_of: datetime | None = None,
        cursor: str | None = Query(None, pattern=REVISION_PATTERN),
        limit: int = Query(20, ge=1, le=20),
        domain: ResearchStrategyService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(
            domain.list(
                tenant_id=user.tenant_id,
                asset=asset,
                product=product,
                timeframe=timeframe,
                as_of=as_of,
                cursor=cursor,
                limit=limit,
            )
        )

    @router.get(
        "/strategies/{strategy_id}/revisions", response_model=tuple[ResearchStrategyRevision, ...]
    )
    async def history(
        strategy_id: str = Path(pattern=STRATEGY_PATTERN),
        as_of: datetime | None = None,
        limit: int = Query(50, ge=1, le=50),
        domain: ResearchStrategyService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(
            domain.history(strategy_id, tenant_id=user.tenant_id, as_of=as_of, limit=limit)
        )

    @router.get("/strategy-revisions/{revision_id}", response_model=ResearchStrategyRevision)
    async def revision(
        revision_id: str = Path(pattern=REVISION_PATTERN),
        as_of: datetime | None = None,
        domain: ResearchStrategyService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(domain.get(revision_id, tenant_id=user.tenant_id, as_of=as_of))

    @router.post(
        "/strategy-revisions/{revision_id}/replay",
        response_model=ResearchStrategyReplay,
        summary="Read-only market scenario; actual fills/funding/PnL remain unevaluated",
    )
    async def replay(
        request: ResearchStrategyReplayRequest,
        revision_id: str = Path(pattern=REVISION_PATTERN),
        domain: ResearchStrategyService = Depends(service),
        user: CurrentUser = Depends(read_role),
    ):
        return await checked(domain.replay(revision_id, request, tenant_id=user.tenant_id))

    return router
