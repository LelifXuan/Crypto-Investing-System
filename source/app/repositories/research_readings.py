"""Tenant-partitioned append-only reading receipts, backed by durable documents."""

import hashlib

from sqlalchemy import and_, or_, select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research_reading import ReadingReceipt

READING_EVENT = "research.reading_capture.v1"


def reading_source(tenant_id):
    return "research-readings:" + hashlib.sha256(tenant_id.encode()).hexdigest()


class ReadingRepository:
    def __init__(self, session, tenant_id):
        self.session, self.tenant_id = session, tenant_id
        self.source = reading_source(tenant_id)

    async def get(self, reading_id):
        row = await self.session.get(EventStore, reading_id)
        if row is None or row.event_type != READING_EVENT or row.source != self.source:
            return None
        item = ReadingReceipt.model_validate(row.payload)
        if (
            item.tenant_id != self.tenant_id
            or item.reading_id != row.event_id
            or row.schema_version != 1
            or row.idempotency_key != item.reading_id
            or row.partition_key != f"{self.source}:{item.asset}:{item.product}"
            or _utc(row.ts_ingest) != item.recorded_at
            or _utc(row.ts_event) != item.as_of
            or item.as_of > item.recorded_at
        ):
            raise ValueError("reading_receipt_identity_invalid")
        return item

    async def append(self, receipt):
        self.session.add(
            EventStore(
                event_id=receipt.reading_id,
                event_type=READING_EVENT,
                schema_version=1,
                source=self.source,
                partition_key=f"{self.source}:{receipt.asset}:{receipt.product}",
                idempotency_key=receipt.reading_id,
                ts_event=receipt.as_of,
                ts_ingest=receipt.recorded_at,
                payload=receipt.model_dump(mode="json"),
            )
        )
        await self.session.flush()

    async def page(self, asset, product, *, after=None, limit=21):
        query = select(EventStore).where(
            EventStore.event_type == READING_EVENT,
            EventStore.source == self.source,
            EventStore.partition_key == f"{self.source}:{asset}:{product}",
        )
        if after:
            query = query.where(
                or_(
                    EventStore.ts_ingest < after.recorded_at,
                    and_(
                        EventStore.ts_ingest == after.recorded_at,
                        EventStore.event_id < after.reading_id,
                    ),
                )
            )
        rows = await self.session.scalars(
            query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id.desc()).limit(limit)
        )
        return tuple(ReadingReceipt.model_validate(row.payload) for row in rows)
