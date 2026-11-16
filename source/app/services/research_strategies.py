"""Explicit, tenant-scoped research registration and read-only execution scenarios."""

import asyncio
from datetime import datetime, timezone

from app.repositories.research_strategies import ResearchStrategyRepository
from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_opportunity import ResearchOpportunityProposal
from app.schemas.research_strategy import (
    ResearchStrategyClose,
    ResearchStrategyPage,
    ResearchStrategyReplay,
    ResearchStrategyRevision,
    strategy_identity,
    strategy_payload_hash,
    strategy_request_hash,
)
from app.schemas.research_strategy_aggregate import StrategyAggregateCost, StrategyAggregateScenario
from app.schemas.research_strategy_liquid import LiquidStrategyScenario
from app.schemas.research_strategy_simulation import StrategySimulationScenario
from app.services.research_strategy_instrument import read_strategy_instrument
from app.services.research_strategy_levels import _digest
from app.services.research_strategy_proposal import finalize_proposal
from app.services.research_strategy_simulation import simulate_strategy
from app.services.research_strategy_sources import project_strategy_sources


class ResearchStrategyError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


class ResearchStrategyService:
    def __init__(self, publications, *, clock=None):
        self.publications, self.database = publications, publications.database
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._source_limit, self._replay_limit = asyncio.Semaphore(2), asyncio.Semaphore(2)

    def cutoff(self, value=None):
        now = ResearchHistory.aware_utc(self.clock())
        try:
            cutoff = ResearchHistory.aware_utc(value) if value is not None else now
        except (ValueError, TypeError, AttributeError) as exc:
            raise ResearchStrategyError("strategy_cutoff_requires_timezone") from exc
        if cutoff > now:
            raise ResearchStrategyError("strategy_cutoff_not_known")
        return cutoff

    async def _resolve(self, terms):
        at = self.cutoff()
        self.cutoff(terms.sources.as_of)
        async with self._source_limit:
            values = await asyncio.gather(
                project_strategy_sources(
                    self.publications,
                    terms.sources,
                    terms.filters,
                    terms.parameters,
                    direction=terms.direction,
                    now=at,
                ),
                read_strategy_instrument(self.publications, terms.instrument, now=at),
                return_exceptions=True,
            )
        for value in values:
            if isinstance(value, BaseException):
                raise value
        return values

    async def preview(self, terms):
        price, catalog = await self._resolve(terms)
        return finalize_proposal(terms, price, catalog, self.cutoff())

    @staticmethod
    def _retry(existing, digest, now):
        if existing.request_hash != digest:
            raise ResearchStrategyError("strategy_idempotency_conflict", 409)
        if now < existing.recorded_at:
            raise ResearchStrategyError("strategy_clock_regression", 409)
        return existing

    async def write(self, request, *, tenant_id, actor_id, strategy_id=None):
        closing = isinstance(request, ResearchStrategyClose)
        if closing and strategy_id is None:
            raise ResearchStrategyError("strategy_close_requires_existing_strategy")
        identity = strategy_identity(tenant_id, request.request_id)
        revision_id = "research-strategy-revision:" + identity
        digest = strategy_request_hash(request, strategy_id)
        # A retry must remain possible during source outages and after expiry.
        async with self.database.session_factory() as session:
            existing = await ResearchStrategyRepository(session, tenant_id).revision(revision_id)
        if existing is not None:
            return self._retry(existing, digest, self.cutoff())
        resolved = None if closing else await self._resolve(request.terms)
        async with self.database.writer_session() as session:
            repo = ResearchStrategyRepository(session, tenant_id)
            at = self.cutoff()
            existing = await repo.revision(revision_id)
            if existing is not None:
                return self._retry(existing, digest, at)
            previous = await repo.head(strategy_id) if strategy_id else None
            if strategy_id and previous is None:
                raise ResearchStrategyError("strategy_not_found", 404)
            if request.expected_revision_id != (previous.revision_id if previous else None):
                raise ResearchStrategyError("strategy_revision_conflict", 409)
            if previous and previous.status == "closed":
                raise ResearchStrategyError("strategy_already_closed", 409)
            if previous and at < previous.recorded_at:
                raise ResearchStrategyError("strategy_clock_regression", 409)
            if closing:
                proposal = previous.proposal
            else:
                if previous:
                    old, new = previous.proposal.terms, request.terms
                    if (
                        old.sources.series != new.sources.series
                        or old.direction != new.direction
                        or old.parameters.family != new.parameters.family
                    ):
                        raise ResearchStrategyError(
                            "strategy_market_direction_or_family_cannot_change"
                        )
                if at < request.terms.sources.as_of:
                    raise ResearchStrategyError("strategy_clock_regression", 409)
                proposal = finalize_proposal(request.terms, *resolved, at)
                price = proposal.price_qualification
                # Unknown reference ranks can be recorded as a blocked research
                # hypothesis. Missing/corrupt roots or catalog cannot be frozen.
                if (
                    price.checks.get("published_roots") != "pass"
                    or price.checks.get("archive_reconstruction") != "pass"
                    or price.formation is None
                ):
                    raise ResearchStrategyError("strategy_source_archives_not_verifiable", 409)
                if proposal.instrument_projection.status != "available":
                    raise ResearchStrategyError(
                        "strategy_instrument_not_verifiable_at_registration", 409
                    )
            revision = ResearchStrategyRevision(
                strategy_id=strategy_id or "research-strategy:" + identity,
                revision_id=revision_id,
                revision_number=previous.revision_number + 1 if previous else 1,
                previous_revision_id=previous.revision_id if previous else None,
                tenant_id=tenant_id,
                actor_id=actor_id,
                recorded_at=at,
                status="closed" if closing else "active",
                request_hash=digest,
                proposal_hash=strategy_payload_hash(proposal),
                request=request,
                proposal=proposal,
            )
            await repo.append(revision)
            return revision

    async def get(self, revision_id, *, tenant_id, as_of=None):
        cutoff = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            value = await ResearchStrategyRepository(session, tenant_id).revision(
                revision_id, as_of=cutoff
            )
        if value is None:
            raise ResearchStrategyError("strategy_revision_not_found", 404)
        return value

    async def history(self, strategy_id, *, tenant_id, as_of=None, limit=50):
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ResearchStrategyError("strategy_history_limit_invalid")
        cutoff = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            values = await ResearchStrategyRepository(session, tenant_id).history(
                strategy_id,
                as_of=cutoff,
                limit=limit,
            )
        if not values:
            raise ResearchStrategyError("strategy_not_found", 404)
        return values

    async def list(
        self, *, tenant_id, asset, product, timeframe, as_of=None, cursor=None, limit=20
    ):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ResearchStrategyError("strategy_page_limit_invalid")
        cutoff = self.cutoff(as_of)
        series = ResearchSeries(asset=asset, product=product, timeframe=timeframe)
        async with self.database.session_factory() as session:
            repo = ResearchStrategyRepository(session, tenant_id)
            position = None
            if cursor:
                anchor = await repo.revision(cursor, as_of=cutoff)
                if anchor is None or anchor.proposal.terms.sources.series != series:
                    raise ResearchStrategyError("strategy_cursor_invalid")
                position = anchor.recorded_at, anchor.revision_id
            rows = await repo.list_heads(series, as_of=cutoff, cursor=position, limit=limit + 1)
        return ResearchStrategyPage(
            items=rows[:limit],
            as_of=cutoff,
            next_cursor=rows[limit - 1].revision_id if len(rows) > limit else None,
        )

    async def _replay_sources(self, revision, request, cutoff):
        proposal = revision.proposal
        frozen = (
            proposal.price_qualification.trigger_price,
            proposal.price_qualification.primary_price,
        )
        roots = await asyncio.gather(
            *[
                self.publications.snapshot(value.snapshot_id, as_of=revision.recorded_at)
                for value in frozen
            ],
            self.publications.snapshot(request.evaluation_snapshot_id, as_of=cutoff),
            return_exceptions=True,
        )
        for value in roots:
            if isinstance(value, BaseException):
                raise value
        if tuple(roots[:2]) != frozen:
            raise ResearchStrategyError(
                "strategy_original_price_receipts_changed_or_unavailable", 503
            )
        snapshot = roots[2]
        if snapshot is None:
            raise ResearchStrategyError("strategy_evaluation_snapshot_not_known", 404)
        if snapshot.analysis.series != proposal.terms.sources.series:
            raise ResearchStrategyError("strategy_evaluation_scope_mismatch")
        catalog = await read_strategy_instrument(
            self.publications, proposal.terms.instrument, now=revision.recorded_at
        )
        if catalog != proposal.instrument_projection:
            raise ResearchStrategyError(
                "strategy_original_catalog_archive_changed_or_unavailable", 503
            )
        return snapshot, frozen

    async def replay(self, revision_id, request, *, tenant_id):
        cutoff = self.cutoff(request.as_of)
        revision = await self.get(revision_id, tenant_id=tenant_id, as_of=cutoff)
        if revision.status == "closed":
            raise ResearchStrategyError(
                "strategy_closed_revision_use_previous_active_revision", 409
            )
        opportunity = isinstance(revision.proposal, ResearchOpportunityProposal)
        if revision.proposal.status != (
            "ready_for_opportunity_decision" if opportunity else "ready_for_market_scenario"
        ):
            raise ResearchStrategyError(
                "strategy_registered_proposal_not_ready_for_simulation", 409
            )
        async with self.database.session_factory() as session:
            successor = await ResearchStrategyRepository(session, tenant_id).successor(
                revision, as_of=cutoff
            )
        proposal = revision.proposal
        async with self._replay_limit:
            try:
                snapshot, frozen = await self._replay_sources(revision, request, cutoff)
                histories = await asyncio.gather(
                    self.publications.history(frozen[0]),
                    self.publications.history(snapshot),
                    self.publications.history(frozen[1]),
                    return_exceptions=True,
                )
                for value in histories:
                    if isinstance(value, BaseException):
                        raise value
                old = {bar.ts_open: bar for bar in histories[0].candles}
                overlap = [bar for bar in histories[1].candles if bar.ts_open in old]
                if not overlap or any(bar != old[bar.ts_open] for bar in overlap):
                    raise ResearchStrategyError(
                        "strategy_evaluation_formation_prefix_revised_or_unavailable", 409
                    )
                scenario_type = (
                    LiquidStrategyScenario
                    if opportunity
                    else StrategyAggregateScenario
                    if isinstance(proposal.terms.costs, StrategyAggregateCost)
                    else StrategySimulationScenario
                )
                scenario = scenario_type(
                    quantity="1" if opportunity else proposal.sizing.quantity,
                    costs=proposal.terms.costs,
                    levels_hash=_digest(proposal.levels),
                )
                ended = successor.recorded_at if successor else None
                simulation = await asyncio.to_thread(
                    simulate_strategy,
                    proposal.levels,
                    proposal.terms.parameters,
                    proposal.instrument_projection.instrument,
                    scenario,
                    histories[1],
                    as_of=cutoff,
                    entry_end_at=ended,
                )
            except ResearchStrategyError:
                raise
            except (ValueError, OSError, TypeError, KeyError) as exc:
                raise ResearchStrategyError(
                    "strategy_replay_archive_or_scenario_invalid", 503
                ) from exc
        return ResearchStrategyReplay(
            revision_id=revision_id,
            evaluation_snapshot_id=snapshot.snapshot_id,
            entry_end_at=ended,
            simulation=simulation,
        )
