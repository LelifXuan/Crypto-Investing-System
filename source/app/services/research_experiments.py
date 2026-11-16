"""Explicit local experiment registration; no execution, fetching or probability claim."""

from datetime import datetime, timezone

from app.repositories.research_experiment_catalog import ResearchExperimentCatalogRepository
from app.repositories.research_experiments import ResearchExperimentRepository
from app.schemas.research import ResearchHistory
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash
from app.schemas.research_strategy_experiment import (
    ExperimentHistoryPage,
    ExperimentRecord,
)


class ResearchExperimentError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


class ResearchExperimentService:
    def __init__(self, database, *, clock=None):
        self.database = database
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def cutoff(self, value=None):
        now = ResearchHistory.aware_utc(self.clock())
        try:
            at = ResearchHistory.aware_utc(value) if value is not None else now
        except (ValueError, TypeError, AttributeError) as exc:
            raise ResearchExperimentError("experiment_cutoff_requires_timezone") from exc
        if at > now:
            raise ResearchExperimentError("experiment_cutoff_not_known")
        return at

    async def register(self, request, *, tenant_id, actor_id):
        identity = "research-experiment:" + strategy_identity(tenant_id, request.request_id)
        digest = strategy_payload_hash(request)
        # One writer transaction covers head/count checks, append, flush and
        # commit/rollback. Even an idempotent retry never reinterprets old clocks.
        async with self.database.writer_session() as session:
            repo = ResearchExperimentRepository(session, tenant_id)
            at = self.cutoff()
            old = await repo.record(identity)
            if old:
                if old.request_hash != digest:
                    raise ResearchExperimentError("experiment_idempotency_conflict", 409)
                if at < old.recorded_at:
                    raise ResearchExperimentError("experiment_clock_regression", 409)
                return old
            previous = await repo.head(request.protocol.campaign_id)
            count = await repo.count(request.protocol.campaign_id)
            if request.expected_registration_id != (previous.registration_id if previous else None):
                raise ResearchExperimentError("experiment_campaign_head_conflict", 409)
            if count != (previous.attempt_number if previous else 0):
                raise ResearchExperimentError("experiment_attempt_chain_incomplete", 409)
            if previous and at < previous.recorded_at:
                raise ResearchExperimentError("experiment_clock_regression", 409)
            if request.protocol.declared_previous_attempts < max(
                count,
                previous.protocol.declared_previous_attempts + 1 if previous else 0,
            ):
                raise ResearchExperimentError("experiment_previous_attempts_cannot_be_hidden", 409)
            # A campaign's holdout clock/universe cannot be moved after trying
            # parameters. A different cohort must remain a separate campaign.
            if previous and any(
                getattr(previous.protocol, name) != getattr(request.protocol, name)
                for name in (
                    "version",
                    "primary_result",
                    "cohort",
                    "universe",
                    "direction",
                    "development",
                    "validation",
                    "test",
                )
            ):
                raise ResearchExperimentError("experiment_campaign_scope_or_split_changed", 409)
            if request.protocol.cohort == "prospective_pit" and request.protocol.test.start < at:
                raise ResearchExperimentError("experiment_prospective_test_already_started", 409)
            if (
                request.protocol.cohort == "archive_prefix_diagnostic"
                and request.protocol.test.end > at
            ):
                raise ResearchExperimentError("experiment_diagnostic_window_not_ended")
            record = ExperimentRecord(
                version="research-experiment-registration-v2"
                if request.protocol.version == "opportunity-experiment-protocol-v1"
                else "research-experiment-registration-v1",
                registration_id=identity,
                previous_registration_id=previous.registration_id if previous else None,
                attempt_number=count + 1,
                tenant_id=tenant_id,
                actor_id=actor_id,
                request=request,
                protocol=request.protocol,
                recorded_at=at,
                request_hash=digest,
                protocol_hash=strategy_payload_hash(request.protocol),
            )
            await repo.append(record)
            await ResearchExperimentCatalogRepository(session, tenant_id).index_registration(
                record, at=at
            )
        return record

    async def get(self, identity, *, tenant_id, as_of=None):
        at = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            value = await ResearchExperimentRepository(session, tenant_id).record(
                identity, as_of=at
            )
        if value is None:
            raise ResearchExperimentError("experiment_not_found", 404)
        return value

    async def history(self, campaign_id, *, tenant_id, as_of=None, limit=50):
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
            raise ResearchExperimentError("experiment_history_limit_out_of_range")
        at = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            return await ResearchExperimentRepository(session, tenant_id).history(
                campaign_id, as_of=at, limit=limit
            )

    async def history_page(
        self,
        campaign_id,
        *,
        tenant_id,
        as_of=None,
        limit=50,
        cursor=None,
        snapshot_id=None,
    ):
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
            raise ResearchExperimentError("experiment_history_limit_out_of_range")
        if cursor is not None and (as_of is None or snapshot_id is None):
            raise ResearchExperimentError("experiment_cursor_requires_original_cutoff_and_snapshot")
        at = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            repo = ResearchExperimentRepository(session, tenant_id)
            if snapshot_id is not None:
                snapshot = await repo.record(snapshot_id, as_of=at)
                if snapshot is None or snapshot.protocol.campaign_id != campaign_id:
                    raise ResearchExperimentError("experiment_history_snapshot_invalid")
            else:
                heads = await repo.history(campaign_id, as_of=at, limit=1)
                snapshot = heads[0] if heads else None
            maximum = snapshot.attempt_number if snapshot else 0
            previous = await repo.record(cursor, as_of=at) if cursor else None
            if cursor and (
                previous is None
                or previous.protocol.campaign_id != campaign_id
                or previous.attempt_number > maximum
            ):
                raise ResearchExperimentError("experiment_history_cursor_invalid")
            values = await repo.history(
                campaign_id,
                as_of=at,
                limit=limit + 1,
                before_attempt=previous.attempt_number if previous else None,
                maximum_attempt=maximum,
            )
            total = await repo.count(campaign_id, as_of=at, maximum_attempt=maximum)
        items = values[:limit]
        return ExperimentHistoryPage(
            items=items,
            as_of=at,
            total_registered_attempts=total,
            snapshot_registration_id=snapshot.registration_id if snapshot else None,
            next_cursor=items[-1].registration_id if len(values) > limit else None,
        )
