"""No fetch or publication: decisions and prices retain separate knowledge clocks."""

import asyncio
from datetime import UTC, datetime

from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_fomc_context import (
    FomcDecisionObservation,
    FomcMarketContext,
    FomcMarketFrame,
)
from app.schemas.research_macro_release_context import MacroPriceReaction
from app.services.research_fomc_reader import FomcHistoryService
from app.services.research_macro_analysis import (
    ResearchMacroAnalysisService,
)
from app.services.research_macro_reactions import closed_bar_reaction


class FomcMarketContextService:
    def __init__(self, publications, *, clock=None):
        self.publications = publications
        self.clock = clock or (lambda: datetime.now(UTC))

    async def _frame(self, asset, product, cutoff, identities):
        history = await FomcHistoryService(
            self.publications.database, self.publications.documents, clock=self.clock
        ).read(as_of=cutoff)
        # Reuse the existing canonical immutable-price scope/clock checks.
        prices, errors = await ResearchMacroAnalysisService(
            self.publications, clock=self.clock
        )._prices(asset, product, cutoff, identities)
        events = []
        for decision in history.records[:8]:
            reactions = []
            for period in ("4h", "1d"):
                if period in prices:
                    snapshot, raw = prices[period]
                    reaction = await asyncio.to_thread(
                        closed_bar_reaction,
                        snapshot,
                        raw,
                        decision.published_at,
                        as_of=cutoff,
                    )
                else:
                    reaction = MacroPriceReaction(
                        series=ResearchSeries(asset=asset, product=product, timeframe=period),
                        event_time=decision.published_at,
                        status="source_unavailable",
                    )
                reactions.append(reaction)
            events.append(FomcDecisionObservation(decision=decision, reactions=tuple(reactions)))
        return FomcMarketFrame(
            as_of=cutoff,
            events=tuple(events),
            issues=history.issues,
            source_errors=tuple(errors),
            scan_limited=history.truncated or len(history.records) > 8,
        )

    async def read(
        self,
        *,
        asset,
        product,
        as_of,
        four_hour_snapshot_id=None,
        day_snapshot_id=None,
        previous_as_of=None,
        previous_four_hour_snapshot_id=None,
        previous_day_snapshot_id=None,
    ):
        if asset not in {"BTC", "ETH", "HYPE", "OKB"} or product not in {
            "SPOT",
            "SWAP",
        }:
            raise ValueError("fomc_market_scope_invalid")
        cutoff = ResearchHistory.aware_utc(as_of)
        if cutoff > ResearchHistory.aware_utc(self.clock()):
            raise ValueError("fomc_cutoff_not_known")
        previous = ResearchHistory.aware_utc(previous_as_of) if previous_as_of else None
        if previous and previous > cutoff:
            raise ValueError("fomc_previous_clock_invalid")
        if previous is None and (previous_four_hour_snapshot_id or previous_day_snapshot_id):
            raise ValueError("fomc_previous_clock_missing")
        current = await self._frame(
            asset, product, cutoff, {"4h": four_hour_snapshot_id, "1d": day_snapshot_id}
        )
        before = (
            await self._frame(
                asset,
                product,
                previous,
                {"4h": previous_four_hour_snapshot_id, "1d": previous_day_snapshot_id},
            )
            if previous
            else None
        )
        return FomcMarketContext(asset=asset, product=product, current=current, previous=before)
