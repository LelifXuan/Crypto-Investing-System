"""Published independent taker/OI and OBV reads; no refresh or execution side effects."""

import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import CurrentUser, require_roles
from app.schemas.research_participation import ResearchParticipationContext
from app.schemas.research_participation_comparison import ParticipationComparisonContext
from app.services.research_participation_comparison_reader import (
    ResearchParticipationComparisonService,
)
from app.services.research_participation_reader import (
    ResearchParticipationError,
    ResearchParticipationService,
)


def make_participation_router(get_workbench):
    router = APIRouter()
    # Each read uses three independent source sessions. Serialize these low
    # frequency projections so concurrent callers do not exceed that budget.
    projections = asyncio.Semaphore(1)

    @router.get(
        "/participation/{asset}",
        response_model=ResearchParticipationContext,
        summary="Read same-root OBV and independent reported spot/swap CVD and quantity OI",
        description=(
            "Read only immutable price and source archives at an explicit UTC knowledge cutoff. "
            "Spot taker, swap taker and base-coin quantity OI retain independent coverage "
            "and errors. USD taker deltas are provider notional amounts, not USDT/base-coin "
            "volume or net capital flow. "
            "Each gap resets a local calculation origin; tail clipping never reseeds it. "
            "Legacy response closure is bounded by a published joint-fact witness and retains "
            "published-scope-claim status; stronger scope requires a hash-bound HTTP "
            "request envelope. Raw-only buckets are known by their selected publication, "
            "not claimed first observation. "
            "Daily output is native daily OBV; CVD and quantity OI remain native 4H. "
            "No external requests, refresh jobs, writes, direction scores, permissions or orders."
        ),
    )
    async def get_participation(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        as_of: datetime = Query(),
        four_hour_snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
        day_snapshot_id: str | None = Query(None, pattern=r"^research-price:[0-9a-f]{64}$"),
        spot_attempt_id: str | None = Query(None, pattern=r"^research-attempt:[0-9a-f]{32}$"),
        swap_attempt_id: str | None = Query(None, pattern=r"^research-attempt:[0-9a-f]{32}$"),
        oi_attempt_id: str | None = Query(None, pattern=r"^research-attempt:[0-9a-f]{32}$"),
        limit: int = Query(120, ge=1, le=480),
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ResearchParticipationContext:
        try:
            async with projections:
                return await ResearchParticipationService(workbench.publications).read(
                    asset=asset,
                    product=product,
                    as_of=as_of,
                    four_hour_snapshot_id=four_hour_snapshot_id,
                    day_snapshot_id=day_snapshot_id,
                    spot_attempt_id=spot_attempt_id,
                    swap_attempt_id=swap_attempt_id,
                    oi_attempt_id=oi_attempt_id,
                    limit=limit,
                )
        except ResearchParticipationError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (ValueError, TypeError, OSError, SQLAlchemyError) as exc:
            raise HTTPException(503, detail="research_participation_unavailable") from exc

    @router.get(
        "/participation-comparisons/{asset}",
        response_model=ParticipationComparisonContext,
        summary="Compare native OBV and independent 4H CVD at common price swing anchors",
        description=(
            "Read all recent eligible price pairs, including pairs without divergence; "
            "MACD matches are not a prerequisite. Compare intervening raw signed volume "
            "or taker deltas, excluding the first anchor delta. Never subtract rounded "
            "cumulative levels or bridge a CVD gap. OI compares observed endpoint quantities "
            "and reports intervening coverage separately; it does not infer long/short direction. "
            "Daily output uses native OBV only. Publication clocks are knowledge floors, "
            "not first observations or historical signal times. "
            "Read only: no source HTTP, jobs, writes, direction votes, permissions or orders."
        ),
    )
    async def get_comparisons(
        asset: Literal["BTC", "ETH", "HYPE", "OKB"],
        product: Literal["SPOT", "SWAP"],
        as_of: datetime = Query(),
        four_hour_snapshot_id: str = Query(pattern=r"^research-price:[0-9a-f]{64}$"),
        day_snapshot_id: str | None = Query(None, pattern=r"^research-price:[0-9a-f]{64}$"),
        spot_attempt_id: str | None = Query(None, pattern=r"^research-attempt:[0-9a-f]{32}$"),
        swap_attempt_id: str | None = Query(None, pattern=r"^research-attempt:[0-9a-f]{32}$"),
        oi_attempt_id: str | None = Query(None, pattern=r"^research-attempt:[0-9a-f]{32}$"),
        limit: int = Query(12, ge=1, le=64),
        expiry_bars: int = Query(12, ge=1, le=120),
        workbench=Depends(get_workbench),
        _: CurrentUser = Depends(require_roles("admin", "trader", "analyst", "viewer")),
    ) -> ParticipationComparisonContext:
        try:
            # Shared with the trace route: at most three source read sessions in total.
            async with projections:
                return await ResearchParticipationComparisonService(workbench.publications).read(
                    asset=asset,
                    product=product,
                    as_of=as_of,
                    four_hour_snapshot_id=four_hour_snapshot_id,
                    day_snapshot_id=day_snapshot_id,
                    spot_attempt_id=spot_attempt_id,
                    swap_attempt_id=swap_attempt_id,
                    oi_attempt_id=oi_attempt_id,
                    limit=limit,
                    expiry_bars=expiry_bars,
                )
        except ResearchParticipationError as exc:
            raise HTTPException(exc.status, detail=str(exc)) from exc
        except (ValueError, TypeError, OSError, SQLAlchemyError) as exc:
            raise HTTPException(
                503, detail="research_participation_comparison_unavailable"
            ) from exc

    return router
