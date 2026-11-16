"""Append-only box facts; the caller owns the COMPLETE writer transaction."""

import hashlib

from sqlalchemy import and_, or_, select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research_compression_episode import ResearchCompressionEpisode

EPISODE_EVENT = "research.compression_episode.v1"


def source_key(tenant_id):
    return "research-compression:" + hashlib.sha256(tenant_id.encode()).hexdigest()


def partition(tenant_id, series):
    return source_key(tenant_id) + ":" + series.key


class CompressionEpisodeRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id

    def _decode(self, row):
        if (
            row is None
            or row.event_type != EPISODE_EVENT
            or row.source != source_key(self.tenant_id)
        ):
            return None
        value = ResearchCompressionEpisode.model_validate(row.payload)
        if value.tenant_id != self.tenant_id:
            return None
        if (
            row.event_id != value.episode_id
            or row.partition_key != partition(self.tenant_id, value.formation.series)
            or _utc(row.ts_ingest) != value.recorded_at
            or _utc(row.ts_event) != value.recorded_at
        ):
            raise ValueError("research_compression_episode_record_invalid")
        return value

    async def get(self, identity, *, as_of=None):
        value = self._decode(await self.session.get(EventStore, identity))
        return (
            value if value is not None and (as_of is None or value.recorded_at <= as_of) else None
        )

    async def append(self, value):
        if value.tenant_id != self.tenant_id:
            raise ValueError("research_compression_episode_tenant_mismatch")
        self.session.add(
            EventStore(
                event_id=value.episode_id,
                event_type=EPISODE_EVENT,
                schema_version=1,
                source=source_key(value.tenant_id),
                partition_key=partition(value.tenant_id, value.formation.series),
                idempotency_key=value.episode_id,
                ts_event=value.recorded_at,
                ts_ingest=value.recorded_at,
                payload=value.model_dump(mode="json"),
            )
        )
        await self.session.flush()

    async def page(self, series, *, as_of, limit, cursor=None):
        query = select(EventStore).where(
            EventStore.event_type == EPISODE_EVENT,
            EventStore.source == source_key(self.tenant_id),
            EventStore.partition_key == partition(self.tenant_id, series),
            EventStore.ts_ingest <= as_of,
        )
        if cursor:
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
