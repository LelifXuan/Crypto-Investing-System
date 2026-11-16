"""Append-only local campaign attempts; the service owns the writer transaction."""

import hashlib

from sqlalchemy import func, select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research_strategy_experiment import ExperimentRecord

EXPERIMENT_EVENT = "research.experiment_registration.v1"
OPPORTUNITY_EXPERIMENT_EVENT = "research.experiment_registration.v2"
EVENT_VERSIONS = {EXPERIMENT_EVENT: 1, OPPORTUNITY_EXPERIMENT_EVENT: 2}


class ResearchExperimentRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id
        self.source = "research-experiments:" + hashlib.sha256(tenant_id.encode()).hexdigest()

    def _decode(self, row):
        if row is None or row.event_type not in EVENT_VERSIONS or row.source != self.source:
            return None
        value = ExperimentRecord.model_validate(row.payload)
        if (
            row.schema_version != EVENT_VERSIONS[row.event_type]
            or value.version != f"research-experiment-registration-v{row.schema_version}"
            or value.tenant_id != self.tenant_id
            or row.event_id != value.registration_id
            or row.partition_key != f"{self.source}:{value.protocol.campaign_id}"
            or _utc(row.ts_ingest) != value.recorded_at
            or _utc(row.ts_event) != value.recorded_at
        ):
            raise ValueError("experiment_archive_identity_invalid")
        return value

    async def record(self, identity, *, as_of=None):
        row = await self.session.get(EventStore, identity)
        if row is not None and as_of is not None and _utc(row.ts_ingest) > as_of:
            return None
        return self._decode(row)

    def _campaign(self, campaign_id):
        return select(EventStore).where(
            EventStore.source == self.source,
            EventStore.event_type.in_(tuple(EVENT_VERSIONS)),
            EventStore.partition_key == f"{self.source}:{campaign_id}",
        )

    async def head(self, campaign_id):
        query = self._campaign(campaign_id).order_by(
            EventStore.payload["attempt_number"].as_integer().desc()
        )
        return self._decode(await self.session.scalar(query.limit(1)))

    async def count(self, campaign_id, *, as_of=None, maximum_attempt=None):
        query = self._campaign(campaign_id)
        if as_of is not None:
            query = query.where(EventStore.ts_ingest <= as_of)
        if maximum_attempt is not None:
            query = query.where(
                EventStore.payload["attempt_number"].as_integer() <= maximum_attempt
            )
        return await self.session.scalar(select(func.count()).select_from(query.subquery()))

    async def history(
        self, campaign_id, *, as_of, limit=50, before_attempt=None, maximum_attempt=None
    ):
        query = self._campaign(campaign_id).where(EventStore.ts_ingest <= as_of)
        if maximum_attempt is not None:
            query = query.where(
                EventStore.payload["attempt_number"].as_integer() <= maximum_attempt
            )
        if before_attempt is not None:
            query = query.where(EventStore.payload["attempt_number"].as_integer() < before_attempt)
        rows = await self.session.scalars(
            query.order_by(EventStore.payload["attempt_number"].as_integer().desc()).limit(limit)
        )
        return tuple(self._decode(row) for row in rows)

    async def append(self, record):
        version = 2 if record.version == "research-experiment-registration-v2" else 1
        self.session.add(
            EventStore(
                event_id=record.registration_id,
                event_type=OPPORTUNITY_EXPERIMENT_EVENT if version == 2 else EXPERIMENT_EVENT,
                schema_version=version,
                source=self.source,
                partition_key=f"{self.source}:{record.protocol.campaign_id}",
                idempotency_key=record.registration_id,
                ts_event=record.recorded_at,
                ts_ingest=record.recorded_at,
                payload=record.model_dump(mode="json"),
            )
        )
        await self.session.flush()
