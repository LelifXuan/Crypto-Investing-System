"""Bounded partition/known-time lookup; never use a current head as past truth."""

from datetime import datetime, timezone

from sqlalchemy import select

from app.db.models.eventing import EventStore


def _range(closed_at_ms, as_of, duration):
    if type(closed_at_ms) is not int or closed_at_ms < 0 or closed_at_ms % duration:
        raise ValueError("historical_bucket_not_aligned")
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("historical_cutoff_requires_timezone")
    closed_at = datetime.fromtimestamp(closed_at_ms // 1000, timezone.utc)
    return closed_at, as_of.astimezone(timezone.utc)


async def known_price_attempts(session, series, *, closed_at_ms, as_of):
    """At most eight transitions in a bounded knowledge interval, newest first.

    Transitions are necessary for A -> B -> A: sorting first-publication times
    alone would incorrectly select B. The service validates payloads and keeps
    a failed latest attempt distinct from an available historical market state.
    """
    start, end = _range(closed_at_ms, as_of, series.duration_ms)
    rows = await session.scalars(
        select(EventStore)
        .where(
            EventStore.event_type == "research.source_attempt.v1",
            EventStore.partition_key == f"research:availability:{series.key}",
            EventStore.ts_ingest >= start,
            EventStore.ts_ingest <= end,
        )
        .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
        .limit(8)
    )
    return list(rows)


async def known_price_row(session, series, *, closed_at_ms, as_of):
    """Legacy publication-only fallback, explicitly lacking a head receipt."""
    start, end = _range(closed_at_ms, as_of, series.duration_ms)
    return await session.scalar(
        select(EventStore)
        .where(
            EventStore.event_type == "research.price_snapshot.v1",
            EventStore.partition_key == f"research-price:{series.key}",
            EventStore.ts_ingest >= start,
            EventStore.ts_ingest <= end,
            EventStore.ts_event == start,
        )
        .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
        .limit(1)
    )
