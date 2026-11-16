"""Append-only diagnostic campaign attempts; caller owns the full writer transaction."""

import hashlib

from sqlalchemy import func, select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research_diagnostic_registry import DiagnosticRegistration

DIAGNOSTIC_REGISTRATION_EVENT = "research.diagnostic_registration.v1"


class DiagnosticRegistrationRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id
        self.source = "research-diagnostics:" + hashlib.sha256(tenant_id.encode()).hexdigest()

    def _decode(self, row):
        if (
            row is None
            or row.event_type != DIAGNOSTIC_REGISTRATION_EVENT
            or row.source != self.source
        ):
            return None
        record = DiagnosticRegistration.model_validate(row.payload)
        if (
            row.schema_version != 1
            or row.event_id != record.registration_id
            or record.tenant_id != self.tenant_id
            or row.partition_key != f"{self.source}:{record.request.protocol.campaign_id}"
            or _utc(row.ts_ingest) != record.recorded_at
            or _utc(row.ts_event) != record.recorded_at
        ):
            raise ValueError("diagnostic_registration_event_identity_invalid")
        return record

    async def record(self, identity, *, as_of=None):
        row = await self.session.get(EventStore, identity)
        if row is not None and as_of is not None and _utc(row.ts_ingest) > as_of:
            return None
        return self._decode(row)

    def _campaign(self, campaign_id, *, as_of=None, maximum_attempt=None):
        query = select(EventStore).where(
            EventStore.event_type == DIAGNOSTIC_REGISTRATION_EVENT,
            EventStore.source == self.source,
            EventStore.partition_key == f"{self.source}:{campaign_id}",
        )
        if as_of is not None:
            query = query.where(EventStore.ts_ingest <= as_of)
        if maximum_attempt is not None:
            query = query.where(
                EventStore.payload["attempt_number"].as_integer() <= maximum_attempt
            )
        return query

    async def count(self, campaign_id, *, as_of=None, maximum_attempt=None):
        query = self._campaign(campaign_id, as_of=as_of, maximum_attempt=maximum_attempt)
        return await self.session.scalar(select(func.count()).select_from(query.subquery()))

    async def history(
        self, campaign_id, *, as_of, limit=50, maximum_attempt=None, before_attempt=None
    ):
        query = self._campaign(campaign_id, as_of=as_of, maximum_attempt=maximum_attempt)
        if before_attempt is not None:
            query = query.where(EventStore.payload["attempt_number"].as_integer() < before_attempt)
        rows = await self.session.scalars(
            query.order_by(EventStore.payload["attempt_number"].as_integer().desc()).limit(limit)
        )
        return tuple(self._decode(row) for row in rows)

    async def append(self, record):
        self.session.add(
            EventStore(
                event_id=record.registration_id,
                event_type=DIAGNOSTIC_REGISTRATION_EVENT,
                schema_version=1,
                source=self.source,
                partition_key=f"{self.source}:{record.request.protocol.campaign_id}",
                idempotency_key=record.registration_id,
                ts_event=record.recorded_at,
                ts_ingest=record.recorded_at,
                payload=record.model_dump(mode="json"),
            )
        )
        await self.session.flush()
