"""Frozen source manifests and retrospective attempts, without jobs or execution."""

import asyncio
from datetime import datetime, timezone

from app.repositories.research_diagnostic_registry import DiagnosticRegistrationRepository
from app.schemas.research import ResearchHistory
from app.schemas.research_diagnostic_registry import (
    DiagnosticRegisteredInputs,
    DiagnosticRegistration,
    DiagnosticRegistrationPage,
    DiagnosticRegistrationWrite,
)
from app.schemas.research_strategy import strategy_identity, strategy_payload_hash
from app.services.research_diagnostic_sources import DiagnosticLoadedInputs, load_diagnostic_sources


class DiagnosticRegistryError(ValueError):
    def __init__(self, code, status=422):
        super().__init__(code)
        self.status = status


class DiagnosticRegistryService:
    def __init__(self, publications, *, clock=None):
        self.publications, self.database = publications, publications.database
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._source_limit = asyncio.Semaphore(2)

    def cutoff(self, value=None):
        now = ResearchHistory.aware_utc(self.clock())
        try:
            at = ResearchHistory.aware_utc(value) if value is not None else now
        except (ValueError, TypeError, AttributeError) as exc:
            raise DiagnosticRegistryError("diagnostic_cutoff_requires_timezone") from exc
        if at > now:
            raise DiagnosticRegistryError("diagnostic_cutoff_not_known")
        return at

    def _retry(self, record, digest, at):
        if record.request_hash != digest:
            raise DiagnosticRegistryError("diagnostic_idempotency_conflict", 409)
        if at < record.recorded_at:
            raise DiagnosticRegistryError("diagnostic_clock_regression", 409)
        return record

    @staticmethod
    def _campaign(previous, request, count):
        if request.expected_registration_id != (previous.registration_id if previous else None):
            raise DiagnosticRegistryError("diagnostic_campaign_head_conflict", 409)
        if count != (previous.attempt_number if previous else 0):
            raise DiagnosticRegistryError("diagnostic_attempt_chain_incomplete", 409)
        if request.protocol.declared_previous_attempts < max(
            count, previous.request.protocol.declared_previous_attempts + 1 if previous else 0
        ):
            raise DiagnosticRegistryError("diagnostic_previous_attempts_cannot_be_hidden", 409)
        if previous and any(
            getattr(previous.request.protocol, field) != getattr(request.protocol, field)
            for field in (
                "version",
                "cohort",
                "universe",
                "direction",
                "development",
                "validation",
                "test",
                "primary_result",
                "return_basis",
                "overlap_policy",
                "bar_availability_assumption",
                "observation_basis",
            )
        ):
            raise DiagnosticRegistryError("diagnostic_campaign_scope_or_split_changed", 409)

    async def register(self, request, *, tenant_id, actor_id):
        request = DiagnosticRegistrationWrite.model_validate(request)
        identity = "research-diagnostic:" + strategy_identity(tenant_id, request.request_id)
        digest, source_cutoff = strategy_payload_hash(request), self.cutoff()
        async with self.database.session_factory() as session:
            old = await DiagnosticRegistrationRepository(session, tenant_id).record(identity)
        if old is not None:
            return self._retry(old, digest, source_cutoff)
        if request.protocol.test.end > source_cutoff:
            raise DiagnosticRegistryError("diagnostic_historical_window_not_ended")
        # Rebuilds are read-only and off the event loop; never hold the writer
        # across archive reads, source validation or indicator calculations.
        async with self._source_limit:
            loaded = await load_diagnostic_sources(
                self.publications, request.sources, as_of=source_cutoff
            )
        inputs = DiagnosticRegisteredInputs(
            receipts=loaded.receipts,
            source_hashes={
                key: strategy_payload_hash(value) for key, value in loaded.sources.items()
            },
        )
        async with self.database.writer_session() as session:
            repo, accepted = DiagnosticRegistrationRepository(session, tenant_id), self.cutoff()
            old = await repo.record(identity)
            if old is not None:
                return self._retry(old, digest, accepted)
            if accepted < source_cutoff:
                raise DiagnosticRegistryError("diagnostic_clock_regression", 409)
            heads = await repo.history(request.protocol.campaign_id, as_of=accepted, limit=1)
            previous = heads[0] if heads else None
            count = await repo.count(request.protocol.campaign_id)
            self._campaign(previous, request, count)
            if previous and accepted < previous.recorded_at:
                raise DiagnosticRegistryError("diagnostic_clock_regression", 409)
            record = DiagnosticRegistration(
                registration_id=identity,
                previous_registration_id=previous.registration_id if previous else None,
                attempt_number=count + 1,
                tenant_id=tenant_id,
                actor_id=actor_id,
                source_cutoff=source_cutoff,
                recorded_at=accepted,
                request=request,
                request_hash=digest,
                protocol_hash=strategy_payload_hash(request.protocol),
                inputs=inputs,
                input_manifest_hash=strategy_payload_hash(inputs),
            )
            await repo.append(record)
        return record

    async def get(self, identity, *, tenant_id, as_of=None):
        at = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            record = await DiagnosticRegistrationRepository(session, tenant_id).record(
                identity, as_of=at
            )
        if record is None:
            raise DiagnosticRegistryError("diagnostic_registration_not_found", 404)
        return record

    async def frozen_sources(self, record):
        # An unavailable receipt never changes just because that source appeared
        # later. A verified receipt must still reconstruct exactly; if lost or
        # changed, fail execution rather than silently downgrade the dataset.
        selected = tuple(v.selection for v in record.inputs.receipts if v.status == "verified")
        loaded = await load_diagnostic_sources(
            self.publications, selected, as_of=record.source_cutoff
        )
        original = tuple(v for v in record.inputs.receipts if v.status == "verified")
        if loaded.receipts != original or any(
            strategy_payload_hash(value) != record.inputs.source_hashes.get(key)
            for key, value in loaded.sources.items()
        ):
            raise DiagnosticRegistryError("diagnostic_frozen_sources_unavailable_or_changed", 503)
        return DiagnosticLoadedInputs(sources=loaded.sources, receipts=record.inputs.receipts)

    async def history_page(
        self, campaign_id, *, tenant_id, as_of=None, limit=50, cursor=None, snapshot_id=None
    ):
        if type(limit) is not int or not 1 <= limit <= 50:
            raise DiagnosticRegistryError("diagnostic_history_limit_invalid")
        if cursor is not None and (as_of is None or snapshot_id is None):
            raise DiagnosticRegistryError("diagnostic_cursor_requires_cutoff_and_snapshot")
        at = self.cutoff(as_of)
        async with self.database.session_factory() as session:
            repo = DiagnosticRegistrationRepository(session, tenant_id)
            if snapshot_id is None:
                heads = await repo.history(campaign_id, as_of=at, limit=1)
                anchor = heads[0] if heads else None
            else:
                anchor = await repo.record(snapshot_id, as_of=at)
                if anchor is None or anchor.request.protocol.campaign_id != campaign_id:
                    raise DiagnosticRegistryError("diagnostic_history_snapshot_invalid")
            maximum = anchor.attempt_number if anchor else 0
            position = await repo.record(cursor, as_of=at) if cursor else None
            if cursor and (
                position is None
                or position.request.protocol.campaign_id != campaign_id
                or position.attempt_number > maximum
            ):
                raise DiagnosticRegistryError("diagnostic_history_cursor_invalid")
            rows = await repo.history(
                campaign_id,
                as_of=at,
                limit=limit + 1,
                maximum_attempt=maximum,
                before_attempt=position.attempt_number if position else None,
            )
            count = await repo.count(campaign_id, as_of=at, maximum_attempt=maximum)
            if count != maximum:
                raise DiagnosticRegistryError("diagnostic_attempt_chain_incomplete", 409)
        return DiagnosticRegistrationPage(
            items=rows[:limit],
            as_of=at,
            total_registered_attempts=count,
            snapshot_registration_id=anchor.registration_id if anchor else None,
            next_cursor=rows[limit - 1].registration_id if len(rows) > limit else None,
        )
