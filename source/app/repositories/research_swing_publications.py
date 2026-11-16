"""Append-only swing publications and head transitions in the existing event store.

The caller owns writer_session through commit/rollback. Reads never load a
checkpoint, refit evidence, fetch sources, repair heads or create refresh jobs.
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_swing_publication import (
    SwingHeadTransition,
    SwingPublication,
    SwingPublicationAttempt,
    SwingPublishedRead,
)

SWING_EVENT = "research.swing_publication.v1"
HEAD_EVENT = "research.swing_head.v1"
ATTEMPT_EVENT = "research.swing_attempt.v1"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def utc(value):
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def _decode(row, schema, kind, series, identity_field, time_field, *, market_time=False):
    item = schema.model_validate(row.payload)
    expected_time = (
        EPOCH + timedelta(milliseconds=item.event_time_ms)
        if market_time
        else getattr(item, time_field)
    )
    if (
        row.event_type != kind
        or row.schema_version != 1
        or row.source != series.provider
        or row.partition_key != f"{kind}:{series.key}"
        or item.series != series
        or getattr(item, identity_field) != row.event_id
        or row.idempotency_key != row.event_id
        or utc(row.ts_ingest) != getattr(item, time_field)
        or utc(row.ts_event) != expected_time
    ):
        raise ValueError("swing_stored_record_invalid")
    return item


class SwingPublicationRepository:
    def __init__(self, session):
        self.session = session

    async def _rows(self, series, kind, *, as_of=None, limit=8, statuses=None):
        query = select(EventStore).where(
            EventStore.event_type == kind,
            EventStore.partition_key == f"{kind}:{series.key}",
        )
        if as_of is not None:
            query = query.where(EventStore.ts_ingest <= as_of)
        if statuses is not None:
            query = query.where(EventStore.payload["status"].as_string().in_(statuses))
        return list(
            (
                await self.session.scalars(
                    query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id.desc()).limit(
                        limit
                    )
                )
            ).all()
        )

    async def publication(self, identity, series, *, as_of):
        row = await self.session.get(EventStore, identity)
        if row is None:
            raise ValueError("swing_publication_missing")
        item = _decode(
            row,
            SwingPublication,
            SWING_EVENT,
            series,
            "snapshot_id",
            "published_at",
            market_time=True,
        )
        source = await self.session.get(EventStore, item.price_snapshot_id)
        if source is None:
            raise ValueError("swing_source_publication_missing")
        price = ResearchPriceSnapshot.model_validate(source.payload)
        analysis = price.analysis
        if (
            source.event_type != "research.price_snapshot.v1"
            or source.schema_version != 1
            or source.source != series.provider
            or source.partition_key != f"research-price:{series.key}"
            or source.event_id != price.snapshot_id
            or analysis.series != series
            or utc(source.ts_ingest) != price.published_at
            or utc(source.ts_event) != EPOCH + timedelta(milliseconds=analysis.event_time_ms)
            or item.published_at > as_of
            or item.source_input_hash != analysis.input_hash
            or item.history_document != price.history_document
            or item.price_published_at != price.published_at
            or item.source_available_at != analysis.available_at
            or item.source_url != analysis.source_url
            or item.event_time_ms != analysis.event_time_ms
            or item.origin_open_ms > analysis.first_open_ms
            or item.closed_bars < analysis.closed_bars
        ):
            raise ValueError("swing_source_publication_mismatch")
        if item.previous_snapshot_id:
            parent_row = await self.session.get(EventStore, item.previous_snapshot_id)
            if parent_row is None:
                raise ValueError("swing_publication_parent_missing")
            parent = _decode(
                parent_row,
                SwingPublication,
                SWING_EVENT,
                series,
                "snapshot_id",
                "published_at",
                market_time=True,
            )
            if parent.published_at > item.published_at or (
                item.mode == "continuation"
                and (
                    item.lineage_id != parent.lineage_id
                    or item.origin_open_ms != parent.origin_open_ms
                    or item.closed_bars < parent.closed_bars
                )
            ):
                raise ValueError("swing_publication_parent_invalid")
        return item

    async def structure_for_input(self, series, price_id, frame_id, *, as_of):
        """Background reuse only: the full native input chain must also match."""
        rows = list(
            (
                await self.session.scalars(
                    select(EventStore)
                    .where(
                        EventStore.event_type == SWING_EVENT,
                        EventStore.partition_key == f"{SWING_EVENT}:{series.key}",
                        EventStore.ts_ingest <= as_of,
                        EventStore.payload["price_snapshot_id"].as_string() == price_id,
                        EventStore.payload["frame_id"].as_string() == frame_id,
                        EventStore.payload["structure"]["version"].as_string()
                        == "published-structure-evidence-v1",
                    )
                    .order_by(EventStore.ts_ingest, EventStore.event_id)
                    .limit(1)
                )
            ).all()
        )
        return await self.publication(rows[0].event_id, series, as_of=as_of) if rows else None

    async def _head(self, row, series, as_of):
        head = _decode(row, SwingHeadTransition, HEAD_EVENT, series, "head_id", "observed_at")
        item = await self.publication(head.snapshot_id, series, as_of=as_of)
        if (
            head.price_snapshot_id != item.price_snapshot_id
            or head.observed_at < item.published_at
            or head.observed_at > as_of
        ):
            raise ValueError("swing_head_publication_mismatch")
        if head.source_attempt_id:
            await self.validate_source_transition(
                series, head.price_snapshot_id, head.source_attempt_id, as_of=head.observed_at
            )
        if head.previous_head_id:
            previous = await self.session.get(EventStore, head.previous_head_id)
            if previous is None:
                raise ValueError("swing_head_parent_missing")
            parent = _decode(
                previous, SwingHeadTransition, HEAD_EVENT, series, "head_id", "observed_at"
            )
            if parent.sequence + 1 != head.sequence or parent.observed_at > head.observed_at:
                raise ValueError("swing_head_parent_invalid")
        return head, item

    async def validate_source_transition(self, series, price_id, attempt_id, *, as_of):
        source = await self.session.get(EventStore, attempt_id)
        if (
            source is None
            or source.event_type != "research.source_attempt.v1"
            or source.source != series.key
            or source.schema_version != 1
            or source.partition_key != f"research:availability:{series.key}"
            or utc(source.ts_ingest) > as_of
            or utc(source.ts_event) != utc(source.ts_ingest)
            or not isinstance(source.payload, dict)
            or source.payload.get("status") != "ready"
            or source.payload.get("snapshot_id") != price_id
        ):
            raise ValueError("swing_head_source_transition_invalid")

    async def read(self, series, *, as_of):
        head = item = attempt = None
        invalid = False
        for row in await self._rows(series, HEAD_EVENT, as_of=as_of):
            try:
                head, item = await self._head(row, series, as_of)
                break
            except (ValueError, TypeError):
                invalid = True
        for row in await self._rows(series, ATTEMPT_EVENT, as_of=as_of):
            try:
                attempt = _decode(
                    row, SwingPublicationAttempt, ATTEMPT_EVENT, series, "attempt_id", "checked_at"
                )
                break
            except (ValueError, TypeError):
                invalid = True
        effective = attempt
        if attempt and attempt.status == "superseded":
            effective = None
            for row in await self._rows(
                series, ATTEMPT_EVENT, as_of=as_of, statuses=("ready", "unchanged", "unavailable")
            ):
                try:
                    effective = _decode(
                        row,
                        SwingPublicationAttempt,
                        ATTEMPT_EVENT,
                        series,
                        "attempt_id",
                        "checked_at",
                    )
                    break
                except (ValueError, TypeError):
                    invalid = True
        failed = (
            effective is not None
            and effective.status == "unavailable"
            and (head is None or effective.checked_at >= head.observed_at)
        )
        error = (
            "swing_stored_record_invalid" if invalid else effective.error_code if failed else None
        )
        return SwingPublishedRead(
            as_of=as_of,
            status="missing"
            if item is None
            else "last_known_good"
            if invalid or failed
            else "ready",
            publication=item,
            head=head,
            attempt=attempt,
            availability_attempt=effective,
            error_code=error,
        )

    async def latest_success(self, series, *, as_of):
        rows = await self._rows(
            series, ATTEMPT_EVENT, as_of=as_of, limit=1, statuses=("ready", "unchanged")
        )
        return (
            _decode(
                rows[0], SwingPublicationAttempt, ATTEMPT_EVENT, series, "attempt_id", "checked_at"
            )
            if rows
            else None
        )

    async def latest_head(self, series):
        rows = await self._rows(series, HEAD_EVENT, limit=1)
        if not rows:
            return None
        # Writer CAS must not silently skip an invalid newest transition.
        head, _ = await self._head(rows[0], series, utc(rows[0].ts_ingest))
        return head

    async def append_publication(self, item):
        existing = await self.session.get(EventStore, item.snapshot_id)
        if existing is not None:
            return await self.publication(item.snapshot_id, item.series, as_of=item.published_at)
        self.session.add(
            EventStore(
                event_id=item.snapshot_id,
                event_type=SWING_EVENT,
                schema_version=1,
                source=item.series.provider,
                partition_key=f"{SWING_EVENT}:{item.series.key}",
                idempotency_key=item.snapshot_id,
                ts_event=EPOCH + timedelta(milliseconds=item.event_time_ms),
                ts_ingest=item.published_at,
                payload=item.model_dump(mode="json"),
            )
        )
        await self.session.flush()
        return item

    async def append_head(self, item, *, previous, source_attempt_id, at):
        if previous and at < previous.observed_at:
            raise ValueError("swing_publication_clock_regressed")
        sequence = previous.sequence + 1 if previous else 1
        head = SwingHeadTransition(
            head_id=f"research-swing-head:{sequence:016d}:{uuid4().hex}",
            sequence=sequence,
            series=item.series,
            snapshot_id=item.snapshot_id,
            previous_head_id=previous.head_id if previous else None,
            price_snapshot_id=item.price_snapshot_id,
            source_attempt_id=source_attempt_id,
            observed_at=at,
        )
        self.session.add(
            EventStore(
                event_id=head.head_id,
                event_type=HEAD_EVENT,
                schema_version=1,
                source=item.series.provider,
                partition_key=f"{HEAD_EVENT}:{item.series.key}",
                idempotency_key=head.head_id,
                ts_event=at,
                ts_ingest=at,
                payload=head.model_dump(mode="json"),
            )
        )
        await self.session.flush()
        return head

    async def append_attempt(
        self, series, *, at, status, error_code=None, price_id=None, snapshot_id=None
    ):
        rows = await self._rows(series, ATTEMPT_EVENT, limit=1)
        previous = (
            _decode(
                rows[0], SwingPublicationAttempt, ATTEMPT_EVENT, series, "attempt_id", "checked_at"
            )
            if rows
            else None
        )
        if previous and at < previous.checked_at:
            raise ValueError("swing_publication_clock_regressed")
        sequence = previous.sequence + 1 if previous else 1
        item = SwingPublicationAttempt(
            attempt_id=f"research-swing-attempt:{sequence:016d}:{uuid4().hex}",
            sequence=sequence,
            series=series,
            checked_at=at,
            status=status,
            error_code=error_code,
            price_snapshot_id=price_id,
            snapshot_id=snapshot_id,
        )
        self.session.add(
            EventStore(
                event_id=item.attempt_id,
                event_type=ATTEMPT_EVENT,
                schema_version=1,
                source=series.provider,
                partition_key=f"{ATTEMPT_EVENT}:{series.key}",
                idempotency_key=item.attempt_id,
                ts_event=at,
                ts_ingest=at,
                payload=item.model_dump(mode="json"),
            )
        )
        await self.session.flush()
        return item
