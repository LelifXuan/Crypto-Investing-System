"""Freeze matched prospective opportunities before the first possible entry bar."""

from app.repositories.research_experiment_opportunities import (
    ResearchExperimentOpportunityRepository,
)
from app.repositories.research_experiments import ResearchExperimentRepository
from app.repositories.research_strategies import ResearchStrategyRepository
from app.schemas.research_experiment_opportunity import (
    ExperimentOpportunityPage,
    ExperimentOpportunityRecord,
    opportunity_source_key,
)
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_opportunity_experiment import OpportunityExperimentEpisode
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash
from app.services.research_experiments import ResearchExperimentError, ResearchExperimentService
from app.services.research_opportunity_experiment_replays import bound_opportunity_contracts


class ResearchExperimentOpportunityService:
    def __init__(self, strategies):
        self.strategies, self.database = strategies, strategies.database
        self.experiments = ResearchExperimentService(self.database, clock=strategies.clock)

    @staticmethod
    def _retry(old, digest, at):
        if old.request_hash != digest:
            raise ResearchExperimentError("experiment_opportunity_idempotency_conflict", 409)
        if at < old.recorded_at:
            raise ResearchExperimentError("experiment_opportunity_clock_regression", 409)
        return old

    async def register(self, request, *, tenant_id, actor_id):
        identity = "research-experiment-opportunity:" + strategy_identity(
            tenant_id, request.request_id
        )
        digest = strategy_payload_hash(request)
        async with self.database.session_factory() as session:
            old = await ResearchExperimentOpportunityRepository(session, tenant_id).record(identity)
        if old is not None:
            return self._retry(old, digest, self.strategies.cutoff())
        at = self.strategies.cutoff()
        registration = await self.experiments.get(
            request.registration_id, tenant_id=tenant_id, as_of=at
        )
        revisions, _, original, activation = await bound_opportunity_contracts(
            registration,
            request.revision_ids,
            self.strategies,
            tenant_id=tenant_id,
            as_of=at,
        )
        async with self.database.writer_session() as session:
            repo = ResearchExperimentOpportunityRepository(session, tenant_id)
            at = self.strategies.cutoff()
            old = await repo.record(identity)
            if old is not None:
                return self._retry(old, digest, at)
            if at < max(registration.recorded_at, *(value.recorded_at for value in revisions)):
                raise ResearchExperimentError("experiment_opportunity_clock_regression", 409)
            # Recheck mutable campaign/contract heads inside the complete writer
            # transaction. No concurrent close or parameter attempt may slip in.
            current = await ResearchExperimentRepository(session, tenant_id).head(
                registration.protocol.campaign_id
            )
            if current is None or current.registration_id != registration.registration_id:
                raise ResearchExperimentError(
                    "experiment_opportunity_requires_current_parameter_attempt", 409
                )
            strategy_repo = ResearchStrategyRepository(session, tenant_id)
            if any([await strategy_repo.successor(value, as_of=at) for value in revisions]):
                raise ResearchExperimentError(
                    "experiment_opportunity_contract_already_changed", 409
                )
            if _epoch_ms(at) >= activation:
                raise ResearchExperimentError(
                    "experiment_opportunity_entry_horizon_already_started", 409
                )
            window = registration.protocol.test
            if not window.start <= at < window.end:
                raise ResearchExperimentError(
                    "experiment_opportunity_outside_registered_test_window", 409
                )
            episode = OpportunityExperimentEpisode(
                episode_id=strategy_payload_hash(
                    dict(
                        registration_id=registration.registration_id,
                        sources=original.model_dump(mode="json"),
                    )
                ),
                series=original.series,
                price_snapshot_id=original.snapshot_id,
                decision_at=at,
                inputs_known_at=at,
            )
            source_key = opportunity_source_key(registration.registration_id, episode)
            if await repo.by_source(registration.registration_id, source_key) is not None:
                raise ResearchExperimentError(
                    "experiment_opportunity_price_root_already_registered", 409
                )
            heads = await repo.history(registration.registration_id, as_of=at, limit=1)
            previous = heads[0] if heads else None
            count = await repo.count(registration.registration_id)
            if count != (previous.opportunity_number if previous else 0):
                raise ResearchExperimentError(
                    "experiment_opportunity_inventory_chain_incomplete", 409
                )
            if previous and at < previous.recorded_at:
                raise ResearchExperimentError("experiment_opportunity_clock_regression", 409)
            record = ExperimentOpportunityRecord(
                opportunity_id=identity,
                previous_opportunity_id=previous.opportunity_id if previous else None,
                opportunity_number=count + 1,
                registration_id=registration.registration_id,
                protocol_hash=registration.protocol_hash,
                source_key=source_key,
                request_hash=digest,
                tenant_id=tenant_id,
                actor_id=actor_id,
                recorded_at=at,
                contracts_known_at=max(value.recorded_at for value in revisions),
                activation_open_ms=activation,
                request=request,
                episode=episode,
            )
            await repo.append(record)
        return record

    async def get(self, identity, *, tenant_id, as_of=None):
        at = self.strategies.cutoff(as_of)
        async with self.database.session_factory() as session:
            value = await ResearchExperimentOpportunityRepository(session, tenant_id).record(
                identity, as_of=at
            )
        if value is None:
            raise ResearchExperimentError("experiment_opportunity_not_found", 404)
        return value

    async def history_page(
        self, registration_id, *, tenant_id, as_of=None, limit=50, cursor=None, snapshot_id=None
    ):
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ResearchExperimentError("experiment_opportunity_limit_invalid")
        if cursor is not None and (as_of is None or snapshot_id is None):
            raise ResearchExperimentError(
                "experiment_opportunity_cursor_requires_cutoff_and_snapshot"
            )
        at = self.strategies.cutoff(as_of)
        await self.experiments.get(registration_id, tenant_id=tenant_id, as_of=at)
        async with self.database.session_factory() as session:
            repo = ResearchExperimentOpportunityRepository(session, tenant_id)
            if snapshot_id is not None:
                anchor = await repo.record(snapshot_id, as_of=at)
                if anchor is None or anchor.registration_id != registration_id:
                    raise ResearchExperimentError("experiment_opportunity_snapshot_invalid")
            else:
                heads = await repo.history(registration_id, as_of=at, limit=1)
                anchor = heads[0] if heads else None
            maximum = anchor.opportunity_number if anchor else 0
            previous = await repo.record(cursor, as_of=at) if cursor else None
            if cursor and (
                previous is None
                or previous.registration_id != registration_id
                or previous.opportunity_number > maximum
            ):
                raise ResearchExperimentError("experiment_opportunity_cursor_invalid")
            rows = await repo.history(
                registration_id,
                as_of=at,
                limit=limit + 1,
                maximum_number=maximum,
                before_number=previous.opportunity_number if previous else None,
            )
            total = await repo.count(registration_id, as_of=at, maximum_number=maximum)
        items = rows[:limit]
        return ExperimentOpportunityPage(
            items=items,
            as_of=at,
            total_registered_opportunities=total,
            snapshot_opportunity_id=anchor.opportunity_id if anchor else None,
            next_cursor=items[-1].opportunity_id if len(rows) > limit else None,
        )
