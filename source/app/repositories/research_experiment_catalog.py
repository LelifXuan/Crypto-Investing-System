"""Monotonic tenant catalog, published inside the registration writer transaction."""

import hashlib

from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.db.models.eventing import EventStore
from app.repositories.research_experiments import EVENT_VERSIONS, ResearchExperimentRepository
from app.repositories.research_repository import _utc
from app.schemas.research_experiment_catalog import (
    ExperimentCatalogEntry,
    ExperimentCatalogSyncReceipt,
    catalog_identity,
)

CATALOG_EVENT = "research.experiment_catalog.v1"
SYNC_EVENT = "research.experiment_catalog_sync.v1"


class ResearchExperimentCatalogRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id
        self.source = (
            "research-experiment-catalog:" + hashlib.sha256(tenant_id.encode()).hexdigest()
        )

    def _decode(self, row, kind):
        if row is None or row.event_type != kind or row.source != self.source:
            return None
        schema = ExperimentCatalogEntry if kind == CATALOG_EVENT else ExperimentCatalogSyncReceipt
        value = schema.model_validate(row.payload)
        identity = value.catalog_id if kind == CATALOG_EVENT else value.sync_id
        at = value.indexed_at if kind == CATALOG_EVENT else value.recorded_at
        if (
            row.event_id != identity
            or row.schema_version != 1
            or row.partition_key != self.source
            or value.tenant_id != self.tenant_id
            or _utc(row.ts_ingest) != at
            or _utc(row.ts_event) != at
        ):
            raise ValueError("experiment_catalog_archive_identity_invalid")
        return value

    async def get(self, identity, *, as_of=None, kind=CATALOG_EVENT):
        row = await self.session.get(EventStore, identity)
        if row is not None and as_of is not None and _utc(row.ts_ingest) > as_of:
            return None
        return self._decode(row, kind)

    def _scope(self, *, as_of=None, maximum=None):
        query = select(EventStore).where(
            EventStore.event_type == CATALOG_EVENT, EventStore.source == self.source
        )
        if as_of is not None:
            query = query.where(EventStore.ts_ingest <= as_of)
        if maximum is not None:
            query = query.where(EventStore.payload["catalog_number"].as_integer() <= maximum)
        return query

    async def history(self, *, as_of=None, maximum=None, before=None, limit=50):
        query = self._scope(as_of=as_of, maximum=maximum)
        if before is not None:
            query = query.where(EventStore.payload["catalog_number"].as_integer() < before)
        rows = await self.session.scalars(
            query.order_by(EventStore.payload["catalog_number"].as_integer().desc()).limit(limit)
        )
        return tuple(self._decode(row, CATALOG_EVENT) for row in rows)

    async def count(self, *, as_of=None, maximum=None):
        return await self.session.scalar(
            select(func.count()).select_from(self._scope(as_of=as_of, maximum=maximum).subquery())
        )

    async def append(self, value, *, kind=CATALOG_EVENT):
        at = value.indexed_at if kind == CATALOG_EVENT else value.recorded_at
        identity = value.catalog_id if kind == CATALOG_EVENT else value.sync_id
        self.session.add(
            EventStore(
                event_id=identity,
                event_type=kind,
                schema_version=1,
                source=self.source,
                partition_key=self.source,
                idempotency_key=identity,
                ts_event=at,
                ts_ingest=at,
                payload=value.model_dump(mode="json"),
            )
        )
        await self.session.flush()

    async def index_registration(self, registration, *, at):
        identity = catalog_identity(self.tenant_id, registration.registration_id)
        existing = await self.get(identity)
        if existing is not None:
            return existing
        if registration.tenant_id != self.tenant_id:
            raise ValueError("experiment_catalog_wrong_tenant")
        heads = await self.history(limit=1)
        head = heads[0] if heads else None
        count = await self.count()
        if count != (head.catalog_number if head else 0):
            raise ValueError("experiment_catalog_chain_incomplete")
        if head and at < head.indexed_at:
            raise ValueError("experiment_catalog_clock_regression")
        value = ExperimentCatalogEntry(
            catalog_id=identity,
            previous_catalog_id=head.catalog_id if head else None,
            catalog_number=count + 1,
            tenant_id=self.tenant_id,
            registration_id=registration.registration_id,
            campaign_id=registration.protocol.campaign_id,
            attempt_number=registration.attempt_number,
            protocol_version=registration.protocol.version,
            protocol_hash=registration.protocol_hash,
            universe=registration.protocol.universe,
            direction=registration.protocol.direction,
            registration_recorded_at=registration.recorded_at,
            indexed_at=at,
        )
        await self.append(value)
        return value

    def _unindexed(self, as_of):
        indexed = aliased(EventStore)
        identities = select(indexed.payload["registration_id"].as_string()).where(
            indexed.event_type == CATALOG_EVENT,
            indexed.source == self.source,
            indexed.ts_ingest <= as_of,
        )
        return select(EventStore).where(
            EventStore.source == ResearchExperimentRepository(self.session, self.tenant_id).source,
            EventStore.event_type.in_(tuple(EVENT_VERSIONS)),
            EventStore.ts_ingest <= as_of,
            EventStore.event_id.not_in(identities),
        )

    async def unindexed(self, *, as_of, limit=100):
        rows = await self.session.scalars(
            self._unindexed(as_of).order_by(EventStore.ts_ingest, EventStore.event_id).limit(limit)
        )
        decoder = ResearchExperimentRepository(self.session, self.tenant_id)
        return tuple(decoder._decode(row) for row in rows)

    async def unindexed_count(self, *, as_of):
        return await self.session.scalar(
            select(func.count()).select_from(self._unindexed(as_of).subquery())
        )

    async def validate_entries(self, entries):
        """One bounded joined-input read, rather than trusting cached labels."""
        if not entries:
            return
        rows = await self.session.scalars(
            select(EventStore).where(
                EventStore.event_id.in_([entry.registration_id for entry in entries])
            )
        )
        decoder = ResearchExperimentRepository(self.session, self.tenant_id)
        originals = {row.event_id: decoder._decode(row) for row in rows}
        for entry in entries:
            original = originals.get(entry.registration_id)
            if original is None or (
                entry.campaign_id,
                entry.attempt_number,
                entry.protocol_version,
                entry.protocol_hash,
                entry.universe,
                entry.direction,
                entry.registration_recorded_at,
            ) != (
                original.protocol.campaign_id,
                original.attempt_number,
                original.protocol.version,
                original.protocol_hash,
                original.protocol.universe,
                original.protocol.direction,
                original.recorded_at,
            ):
                raise ValueError("experiment_catalog_registration_binding_invalid")
