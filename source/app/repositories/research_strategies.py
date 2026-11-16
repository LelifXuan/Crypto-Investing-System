"""Tenant-scoped immutable strategy revisions; caller owns the full writer transaction."""

import hashlib

from sqlalchemy import and_, func, or_, select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research_strategy import ResearchStrategyRevision

STRATEGY_EVENT = "research.strategy_revision.v1"


def strategy_source(tenant_id):
    return "research-strategies:" + hashlib.sha256(tenant_id.encode()).hexdigest()


class ResearchStrategyRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id
        self.source = strategy_source(tenant_id)

    def _decode(self, row):
        if row is None or row.event_type != STRATEGY_EVENT or row.source != self.source:
            return None
        value = ResearchStrategyRevision.model_validate(row.payload)
        if (
            row.schema_version != 1
            or value.tenant_id != self.tenant_id
            or row.event_id != value.revision_id
            or row.partition_key != f"{self.source}:{value.strategy_id}"
            or _utc(row.ts_ingest) != value.recorded_at
            or _utc(row.ts_event) != value.recorded_at
        ):
            raise ValueError("strategy_revision_archive_identity_invalid")
        return value

    async def revision(self, identity, *, as_of=None):
        row = await self.session.get(EventStore, identity)
        if row is not None and as_of is not None and _utc(row.ts_ingest) > as_of:
            return None
        return self._decode(row)

    def _query(self, strategy_id=None):
        query = select(EventStore).where(
            EventStore.event_type == STRATEGY_EVENT, EventStore.source == self.source
        )
        if strategy_id is not None:
            query = query.where(EventStore.partition_key == f"{self.source}:{strategy_id}")
        return query

    async def head(self, strategy_id, *, as_of=None):
        query = self._query(strategy_id)
        if as_of is not None:
            query = query.where(EventStore.ts_ingest <= as_of)
        row = await self.session.scalar(
            query.order_by(
                EventStore.payload["revision_number"].as_integer().desc(),
            ).limit(1)
        )
        return self._decode(row)

    async def history(self, strategy_id, *, as_of, limit=50):
        rows = (
            await self.session.scalars(
                self._query(strategy_id)
                .where(
                    EventStore.ts_ingest <= as_of,
                )
                .order_by(EventStore.payload["revision_number"].as_integer().desc())
                .limit(limit)
            )
        ).all()
        return tuple(self._decode(row) for row in rows)

    async def successor(self, revision, *, as_of):
        row = await self.session.scalar(
            self._query(revision.strategy_id)
            .where(
                EventStore.ts_ingest <= as_of,
                EventStore.payload["revision_number"].as_integer() > revision.revision_number,
            )
            .order_by(EventStore.payload["revision_number"].as_integer())
            .limit(1)
        )
        return self._decode(row)

    async def append(self, revision):
        self.session.add(
            EventStore(
                event_id=revision.revision_id,
                event_type=STRATEGY_EVENT,
                schema_version=1,
                source=self.source,
                partition_key=f"{self.source}:{revision.strategy_id}",
                idempotency_key=revision.revision_id,
                ts_event=revision.recorded_at,
                ts_ingest=revision.recorded_at,
                payload=revision.model_dump(mode="json"),
            )
        )
        await self.session.flush()

    async def list_heads(self, series, *, as_of, cursor=None, limit=21):
        ranked = (
            select(
                EventStore.event_id,
                func.row_number()
                .over(
                    partition_by=EventStore.partition_key,
                    order_by=EventStore.payload["revision_number"].as_integer().desc(),
                )
                .label("rank"),
            )
            .where(
                EventStore.event_type == STRATEGY_EVENT,
                EventStore.source == self.source,
                EventStore.ts_ingest <= as_of,
            )
            .subquery()
        )
        scope = EventStore.payload["proposal"]["terms"]["sources"]["series"]
        query = (
            select(EventStore)
            .join(ranked, ranked.c.event_id == EventStore.event_id)
            .where(
                ranked.c.rank == 1,
                scope["asset"].as_string() == series.asset,
                scope["product"].as_string() == series.product,
                scope["timeframe"].as_string() == series.timeframe,
            )
        )
        if cursor is not None:
            at, identity = cursor
            query = query.where(
                or_(
                    EventStore.ts_ingest < at,
                    and_(EventStore.ts_ingest == at, EventStore.event_id < identity),
                )
            )
        rows = (
            await self.session.scalars(
                query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id.desc()).limit(limit)
            )
        ).all()
        return tuple(self._decode(row) for row in rows)
