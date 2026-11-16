"""Append-only research facts in the existing versioned event store.

No outbox entries: research observations must never reach execution consumers.
The caller must hold DatabaseManager.writer_session for an entire write transaction.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.eventing import EventStore, indexed_event_text
from app.schemas.research import EvidenceFact, EvidenceRecord

EVENT_TYPE = "research.evidence.v1"


def fact_identity(fact: EvidenceFact) -> str:
    identity = [
        fact.family,
        fact.asset,
        fact.metric,
        fact.source,
        fact.source_event_id,
        fact.revision,
    ]
    return "research:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _utc(value: datetime) -> datetime:
    # SQLite DateTime strips tzinfo even though columns are declared UTC.
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def _record(row: EventStore) -> EvidenceRecord:
    return EvidenceRecord(
        fact_id=row.event_id,
        recorded_at=_utc(row.ts_ingest),
        fact=EvidenceFact.model_validate(row.payload),
    )


class ResearchRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def append_fact(self, fact: EvidenceFact, *, recorded_at: datetime) -> EvidenceRecord:
        if recorded_at.tzinfo is None or recorded_at.utcoffset() is None:
            raise ValueError("recorded_at requires timezone")
        recorded_at = recorded_at.astimezone(timezone.utc)
        if recorded_at < fact.available_at:
            raise ValueError("fact_not_yet_available")
        event_id = fact_identity(fact)
        payload = fact.model_dump(mode="json")
        existing = await self.session.get(EventStore, event_id)
        if existing is not None:
            old_payload = existing.payload.copy()
            incoming_payload = payload.copy()
            if (
                old_payload.get("availability_basis") == "first_observed"
                and incoming_payload.get("availability_basis") == "first_observed"
            ):
                # Re-reading an unchanged public document does not make a new
                # revision or move its first-known clock. ts_ingest is retained.
                old_payload.pop("available_at", None)
                incoming_payload.pop("available_at", None)
            if existing.event_type != EVENT_TYPE or old_payload != incoming_payload:
                raise ValueError("immutable_fact_conflict_requires_new_revision")
            return _record(existing)
        row = EventStore(
            event_id=event_id,
            event_type=EVENT_TYPE,
            schema_version=1,
            source=fact.source,
            partition_key=f"research:{fact.asset}:{fact.family}",
            idempotency_key=event_id,
            ts_event=fact.event_time,
            ts_ingest=recorded_at,
            payload=payload,
        )
        self.session.add(row)
        await self.session.flush()
        return _record(row)

    async def facts_as_of(
        self,
        *,
        asset: str,
        family: str,
        as_of: datetime,
        limit: int = 500,
    ) -> list[EvidenceRecord]:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of requires timezone")
        as_of = as_of.astimezone(timezone.utc)
        if not 1 <= limit <= 5000:
            raise ValueError("limit outside 1..5000")
        rows = (
            (
                await self.session.execute(
                    select(EventStore)
                    .where(
                        EventStore.event_type == EVENT_TYPE,
                        EventStore.partition_key == f"research:{asset}:{family}",
                        EventStore.ts_ingest <= as_of,
                        EventStore.ts_event <= as_of,
                    )
                    .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        # Both clocks are required: a backfilled publication timestamp cannot
        # let a document appear in a replay preceding the system's first read.
        return [record for row in rows if (record := _record(row)).fact.available_at <= as_of]

    async def append_source_attempt(self, source: str, result: dict, *, at: datetime) -> str:
        row = EventStore(
            event_id=f"research-attempt:{uuid4().hex}",
            event_type="research.source_attempt.v1",
            schema_version=1,
            source=source,
            partition_key=f"research:availability:{source}",
            ts_event=at,
            ts_ingest=at,
            payload=result,
        )
        self.session.add(row)
        await self.session.flush()
        return row.event_id

    async def facts_page(self, *, asset, family, as_of, limit, after_id=None):
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of requires timezone")
        if not 1 <= limit <= 200:
            raise ValueError("research_history_limit_outside_1_200")
        cutoff = as_of.astimezone(timezone.utc)
        partition = f"research:{asset}:{family}"
        query = select(EventStore).where(
            EventStore.event_type == EVENT_TYPE,
            EventStore.partition_key == partition,
            EventStore.ts_ingest <= cutoff,
            EventStore.ts_event <= cutoff,
        )

        async def read(conditions, size):
            return list(
                (
                    await self.session.scalars(
                        query.where(*conditions)
                        .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
                        .limit(size)
                    )
                ).all()
            )

        if after_id:
            anchor = await self.session.get(EventStore, after_id)
            if (
                anchor is None
                or anchor.event_type != EVENT_TYPE
                or anchor.partition_key != partition
                or _utc(anchor.ts_ingest) > cutoff
                or _utc(anchor.ts_event) > cutoff
            ):
                raise ValueError("research_history_cursor_invalid")
            # Separate the equal-clock tail from older clocks: both reads seek
            # through the composite index, including very large ingest batches.
            rows = await read(
                [EventStore.ts_ingest == anchor.ts_ingest, EventStore.event_id > after_id],
                limit + 1,
            )
            if len(rows) < limit + 1:
                rows += await read([EventStore.ts_ingest < anchor.ts_ingest], limit + 1 - len(rows))
        else:
            rows = await read([], limit + 1)
        records = []
        for row in rows[:limit]:
            record = _record(row)
            if (
                record.fact.asset != asset
                or record.fact.family != family
                or record.fact.source != row.source
            ):
                raise ValueError("research_history_stored_scope_invalid")
            if record.fact.event_time != _utc(row.ts_event):
                raise ValueError("research_history_stored_clock_invalid")
            if record.fact.available_at <= cutoff:
                records.append(record)
        # Anchor the scan, not only visible payloads. Old imported rows with a
        # later available_at can yield a short/empty page with a valid next page.
        return tuple(records), rows[limit - 1].event_id if len(rows) > limit else None

    async def source_attempt_by_id(self, attempt_id: str, *, as_of: datetime):
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of requires timezone")
        row = await self.session.get(EventStore, attempt_id)
        if (
            row is None
            or row.event_type != "research.source_attempt.v1"
            or _utc(row.ts_ingest) > as_of
        ):
            return None
        return {
            "attempt_id": row.event_id,
            "source": row.source,
            "recorded_at": _utc(row.ts_ingest),
            "payload": row.payload,
        }

    async def latest_metrics(
        self, *, asset: str, source: str, metrics: tuple[str, ...], as_of: datetime
    ) -> list[EvidenceRecord]:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of requires timezone")
        if len(metrics) > 10:
            raise ValueError("too_many_research_metrics")
        cutoff = as_of.astimezone(timezone.utc)
        records = []
        # Filter each metric before LIMIT: high-frequency fills must never
        # starve low-frequency queue/stock observations out of a bounded panel.
        for metric in metrics:
            row = await self.session.scalar(
                select(EventStore)
                .where(
                    EventStore.event_type == EVENT_TYPE,
                    EventStore.source == source,
                    indexed_event_text("asset") == asset,
                    indexed_event_text("metric") == metric,
                    EventStore.ts_event <= cutoff,
                    EventStore.ts_ingest <= cutoff,
                )
                .order_by(
                    EventStore.ts_event.desc(), EventStore.ts_ingest.desc(), EventStore.event_id
                )
                .limit(1)
            )
            if row and (record := _record(row)).fact.available_at <= cutoff:
                records.append(record)
        return records

    async def source_attempt_as_of(
        self, source: str, *, as_of: datetime, include_identity: bool = False
    ) -> dict | None:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of requires timezone")
        cutoff = as_of.astimezone(timezone.utc)
        row = await self.session.scalar(
            select(EventStore)
            .where(
                EventStore.event_type == "research.source_attempt.v1",
                EventStore.partition_key == f"research:availability:{source}",
                EventStore.ts_ingest <= cutoff,
            )
            .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
            .limit(1)
        )
        if row is None:
            return None
        return {**row.payload, "attempt_id": row.event_id} if include_identity else row.payload
