"""Explicit derived evaluation without account inputs or external source fetches."""

import asyncio

from app.repositories.research_experiment_results import ResearchExperimentResultRepository
from app.schemas.research_experiment_results import (
    ExperimentEvaluationPage,
    ExperimentEvaluationRecord,
)
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash
from app.schemas.research_strategy_experiment import ExperimentEpisodeSelection
from app.services.research_experiments import ResearchExperimentError
from app.services.research_opportunity_experiment_replays import (
    registered_opportunity_episode_outcomes,
)


class ResearchExperimentResultService:
    def __init__(self, opportunities):
        self.opportunities = opportunities
        self.strategies, self.database = opportunities.strategies, opportunities.database
        self._limit = asyncio.Semaphore(2)

    @staticmethod
    def _retry(old, digest, at):
        if old.request_hash != digest:
            raise ResearchExperimentError("experiment_evaluation_idempotency_conflict", 409)
        if at < old.recorded_at:
            raise ResearchExperimentError("experiment_evaluation_clock_regression", 409)
        return old

    async def evaluate(self, request, *, tenant_id, actor_id):
        identity = "research-experiment-evaluation:" + strategy_identity(
            tenant_id, request.request_id
        )
        digest = strategy_payload_hash(request)
        async with self.database.session_factory() as session:
            old = await ResearchExperimentResultRepository(session, tenant_id).record(identity)
        if old is not None:
            return self._retry(old, digest, self.strategies.cutoff())
        at = self.strategies.cutoff()
        opportunity = await self.opportunities.get(
            request.opportunity_id, tenant_id=tenant_id, as_of=at
        )
        registration = await self.opportunities.experiments.get(
            opportunity.registration_id, tenant_id=tenant_id, as_of=at
        )
        snapshot = await self.strategies.publications.snapshot(
            request.evaluation_snapshot_id, as_of=at
        )
        if snapshot is None:
            raise ResearchExperimentError("experiment_evaluation_snapshot_not_known", 404)
        if snapshot.analysis.series != opportunity.episode.series:
            raise ResearchExperimentError("experiment_evaluation_snapshot_scope_mismatch")
        async with self._limit:
            rows, diagnostics = await registered_opportunity_episode_outcomes(
                registration,
                ExperimentEpisodeSelection(
                    revision_ids=opportunity.request.revision_ids,
                    evaluation_snapshot_id=snapshot.snapshot_id,
                ),
                self.strategies,
                tenant_id=tenant_id,
                as_of=at,
                decision_at=opportunity.recorded_at,
            )
        if registration.protocol_hash != opportunity.protocol_hash or any(
            r.episode_id != opportunity.episode.episode_id for r in rows
        ):
            raise ResearchExperimentError("experiment_evaluation_original_binding_changed", 409)
        result_hash = strategy_payload_hash(
            dict(rows=[r.model_dump(mode="json") for r in rows], diagnostics=list(diagnostics))
        )
        async with self.database.writer_session() as session:
            repo = ResearchExperimentResultRepository(session, tenant_id)
            accepted = self.strategies.cutoff()
            old = await repo.record(identity)
            if old is not None:
                return self._retry(old, digest, accepted)
            if accepted < at:
                raise ResearchExperimentError("experiment_evaluation_clock_regression", 409)
            heads = await repo.history(opportunity.opportunity_id, as_of=accepted, limit=1)
            previous = heads[0] if heads else None
            if request.expected_evaluation_id != (previous.evaluation_id if previous else None):
                raise ResearchExperimentError("experiment_evaluation_head_conflict", 409)
            count = await repo.count(opportunity.opportunity_id)
            if count != (previous.evaluation_number if previous else 0):
                raise ResearchExperimentError("experiment_evaluation_history_incomplete", 409)
            if previous and (
                at < previous.evaluated_as_of
                or snapshot.published_at < previous.evaluation_published_at
            ):
                raise ResearchExperimentError(
                    "experiment_evaluation_knowledge_clock_regression", 409
                )
            value = ExperimentEvaluationRecord(
                evaluation_id=identity,
                previous_evaluation_id=previous.evaluation_id if previous else None,
                evaluation_number=count + 1,
                opportunity_id=opportunity.opportunity_id,
                registration_id=opportunity.registration_id,
                protocol_hash=opportunity.protocol_hash,
                source_key=opportunity.source_key,
                tenant_id=tenant_id,
                actor_id=actor_id,
                recorded_at=accepted,
                evaluated_as_of=at,
                evaluation_published_at=snapshot.published_at,
                request=request,
                request_hash=digest,
                result_hash=result_hash,
                rows=rows,
                diagnostics=diagnostics,
            )
            await repo.append(value)
        return value

    async def get(self, identity, *, tenant_id, as_of=None):
        at = self.strategies.cutoff(as_of)
        async with self.database.session_factory() as session:
            value = await ResearchExperimentResultRepository(session, tenant_id).record(
                identity, as_of=at
            )
        if value is None:
            raise ResearchExperimentError("experiment_evaluation_not_found", 404)
        return value

    async def history_page(
        self, opportunity_id, *, tenant_id, as_of=None, limit=50, cursor=None, snapshot_id=None
    ):
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ResearchExperimentError("experiment_evaluation_limit_invalid")
        if cursor is not None and (as_of is None or snapshot_id is None):
            raise ResearchExperimentError(
                "experiment_evaluation_cursor_requires_cutoff_and_snapshot"
            )
        at = self.strategies.cutoff(as_of)
        await self.opportunities.get(opportunity_id, tenant_id=tenant_id, as_of=at)
        async with self.database.session_factory() as session:
            repo = ResearchExperimentResultRepository(session, tenant_id)
            if snapshot_id is not None:
                anchor = await repo.record(snapshot_id, as_of=at)
                if anchor is None or anchor.opportunity_id != opportunity_id:
                    raise ResearchExperimentError("experiment_evaluation_snapshot_invalid")
            else:
                heads = await repo.history(opportunity_id, as_of=at, limit=1)
                anchor = heads[0] if heads else None
            maximum = anchor.evaluation_number if anchor else 0
            position = await repo.record(cursor, as_of=at) if cursor else None
            if cursor and (
                position is None
                or position.opportunity_id != opportunity_id
                or position.evaluation_number > maximum
            ):
                raise ResearchExperimentError("experiment_evaluation_cursor_invalid")
            rows = await repo.history(
                opportunity_id,
                as_of=at,
                limit=limit + 1,
                maximum_number=maximum,
                before_number=position.evaluation_number if position else None,
            )
            total = await repo.count(opportunity_id, as_of=at, maximum_number=maximum)
        items = rows[:limit]
        return ExperimentEvaluationPage(
            items=items,
            as_of=at,
            total_evaluations=total,
            snapshot_evaluation_id=anchor.evaluation_id if anchor else None,
            next_cursor=items[-1].evaluation_id if len(rows) > limit else None,
        )
