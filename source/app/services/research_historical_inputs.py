"""Bounded, read-only reconstruction of inputs known before a new 4H close.

No background source is borrowed from the current UI state. Unknown or broken
sources remain explicit, and historical reads have no job/refresh authority.
"""

import asyncio
import logging

from sqlalchemy.exc import SQLAlchemyError

from app.repositories.research_observations import capture_attempt_ids, source_candidate_ids
from app.schemas.research import ResearchHistory
from app.schemas.research_liquidity import LiquidityMarket
from app.schemas.research_observations import (
    ResearchHistoricalResearch,
    ResearchPriceObservations,
)
from app.schemas.research_price import ResearchPriceView
from app.services.coinglass_research import CoinGlassResearchService, metrics_for
from app.services.research_calendar import research_calendar
from app.services.research_chart import build_research_chart
from app.services.research_eth_staking import ETHStakingService
from app.services.research_eth_withdrawals import ETHWithdrawalService
from app.services.research_evidence import ResearchEvidenceService
from app.services.research_liquidity import ResearchLiquidityService
from app.services.research_macro import ResearchMacroService
from app.services.research_onchain import ResearchOnchainService
from app.services.research_technical import trend_systems
from app.services.research_temporal import condition_frame

logger = logging.getLogger("uvicorn.error")


class HistoricalReadJobs:
    def enqueue(self, **kwargs):
        raise AssertionError("research_historical_reads_must_not_enqueue")


async def build_historical_research(
    publications,
    snapshot,
    history,
    context,
    *,
    now,
    include_momentum=False,
    include_classic=False,
    include_indicator_context=False,
    include_horizons=False,
):
    now = ResearchHistory.aware_utc(now)
    known = context.historical
    if known.as_of > now:
        raise ValueError("research_historical_cutoff_not_known")
    asset, product = snapshot.analysis.series.asset, snapshot.analysis.series.product
    base = dict(
        asset=asset,
        product=product,
        as_of=known.as_of,
        current_as_of=context.as_of,
        current_snapshot_id=snapshot.snapshot_id,
        current_day_snapshot_id=context.day_snapshot_id,
    )
    if known.status != "ready":
        return ResearchHistoricalResearch(**base, status="price_unavailable")
    four = await publications.snapshot(known.four_hour.source_snapshot_id, as_of=known.as_of)
    daily = await publications.snapshot(known.daily.source_snapshot_id, as_of=known.as_of)
    if four is None or daily is None:
        return ResearchHistoricalResearch(**base, status="price_unavailable")
    # This endpoint supplies canonical automatic chart references for both
    # periods. It does not reconstruct an unsaved manual Fib/display preference.
    values = dict(
        prices=tuple(
            ResearchPriceView(
                series=s.analysis.series,
                snapshot=s,
                status="ready",
                trend_systems=trend_systems(s.analysis),
            )
            for s in (daily, four)
        )
    )
    errors = []
    source_attempts = set()
    limit = asyncio.Semaphore(3)

    async def read(name, operation):
        async with limit:
            try:
                values[name] = await operation()
                sources = {
                    "onchain": (f"coinmetrics:{asset}",) if asset in {"BTC", "ETH"} else (),
                    "macro_context": ("macro_public:fed_policy", "macro_public:ff_forecasts"),
                    "eth_staking": ("publicnode:eth_state",) if asset == "ETH" else (),
                    "eth_withdrawals": (
                        ("publicnode_blockscout:eth_withdrawals",) if asset == "ETH" else ()
                    ),
                }.get(name, ())
                if sources:
                    async with publications.database.session_factory() as session:
                        for source in sources:
                            source_attempts.update(
                                await source_candidate_ids(
                                    session,
                                    source=source,
                                    as_of=known.as_of,
                                    event_clock=name in {"eth_staking", "eth_withdrawals"},
                                )
                            )
            except (ValueError, KeyError, TypeError, OSError, SQLAlchemyError):
                errors.append(name)
                values[name] = None
                logger.warning(
                    "research historical projection unavailable asset=%s product=%s source=%s",
                    asset,
                    product,
                    name,
                )

    async def observations():
        # Local import breaks a service dependency cycle. The nested call
        # explicitly disables context and history, so reconstruction is depth 1.
        from app.services.research_observations import ResearchObservationService

        bundle = await ResearchObservationService(publications, clock=lambda: now).read(
            asset=asset,
            product=product,
            snapshot_id=four.snapshot_id,
            as_of=known.as_of,
            include_momentum=include_momentum,
            include_classic=include_classic,
            include_indicator_context=include_indicator_context,
            include_horizons=include_horizons,
            day_snapshot_id=daily.snapshot_id
            if include_momentum or include_classic or include_indicator_context or include_horizons
            else None,
        )
        return ResearchPriceObservations.model_validate(
            bundle.model_dump(mode="json", exclude={"historical_research"})
        )

    async def technical(snap, source_history=None):
        source_history = source_history or await publications.history(snap)
        return (await asyncio.to_thread(build_research_chart, snap, source_history, 20)).technical

    async def volatility():
        frozen = await publications.history(four)
        return await asyncio.to_thread(
            condition_frame,
            four,
            frozen,
            closed_by_ms=four.analysis.event_time_ms - 14_400_000,
            basis="truncated_current_history",
        )

    database, documents = publications.database, publications.documents
    jobs = HistoricalReadJobs()
    clock = lambda: now  # noqa: E731 - one fixed clock for all independent readers
    cutoff = known.as_of

    async def paid():
        view = await CoinGlassResearchService(database, clock=clock).view(
            asset, jobs, as_of=cutoff, allow_refresh=False
        )
        identities = set()
        async with database.session_factory() as session:
            for slot in metrics_for(asset):
                identities.update(
                    await capture_attempt_ids(session, asset=asset, slot=slot, as_of=cutoff)
                )
        values["coinglass_attempt_ids"] = tuple(sorted(identities))
        return view

    operations = (
        read("observations", observations),
        read("technical", lambda: technical(four)),
        read("current_technical", lambda: technical(snapshot, history)),
        read("volatility_baseline", volatility),
        read("coinglass", paid),
        read(
            "evidence",
            lambda: ResearchEvidenceService(database, documents, clock=clock).view(
                asset, jobs, as_of=cutoff, allow_refresh=False
            ),
        ),
        read(
            "liquidity",
            lambda: ResearchLiquidityService(database, documents, clock=clock).view(
                LiquidityMarket(asset=asset, product=product),
                jobs,
                as_of=cutoff,
                allow_refresh=False,
            ),
        ),
        read("calendar", lambda: asyncio.to_thread(research_calendar, as_of=cutoff, now=now)),
        read(
            "onchain",
            lambda: ResearchOnchainService(database, documents, clock=clock).view(
                asset, jobs, as_of=cutoff, allow_refresh=False
            ),
        ),
        read(
            "macro_context",
            lambda: ResearchMacroService(database, documents, clock=clock).view(
                jobs, as_of=cutoff, allow_refresh=False
            ),
        ),
        read(
            "eth_staking",
            lambda: ETHStakingService(database, documents, clock=clock).view(
                asset, jobs, as_of=cutoff, allow_refresh=False
            ),
        ),
        read(
            "eth_withdrawals",
            lambda: ETHWithdrawalService(database, documents, clock=clock).view(
                asset, jobs, as_of=cutoff, allow_refresh=False
            ),
        ),
    )
    async with asyncio.TaskGroup() as group:
        for operation in operations:
            group.create_task(operation)
    return ResearchHistoricalResearch(
        **base,
        **values,
        source_attempt_ids=tuple(sorted(source_attempts)),
        status="partial" if errors else "ready",
        source_errors=tuple(sorted(errors)),
    )
