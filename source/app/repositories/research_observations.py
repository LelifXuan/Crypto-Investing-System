"""Indexed, exact-bucket selection at a fixed knowledge cutoff; never writes."""

from datetime import datetime

from sqlalchemy import select

from app.db.models.eventing import EventStore, indexed_event_text
from app.repositories.research_repository import EVENT_TYPE, _record, _utc, fact_identity


async def published_capture(session, *, asset, slot, metric, as_of):
    key = f"coinglass:{asset}:{slot}"
    rows = (
        await session.scalars(
            select(EventStore)
            .where(
                EventStore.event_type == "research.source_attempt.v1",
                EventStore.partition_key == f"research:availability:{key}",
                EventStore.ts_ingest <= as_of,
                EventStore.ts_event <= as_of,
                EventStore.payload["status"].as_string() == "ready",
            )
            .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
            .limit(8)
        )
    ).all()
    for index, row in enumerate(rows):
        try:
            ids = row.payload.get("fact_ids")
            if (
                row.schema_version != 1
                or row.source != key
                or not isinstance(ids, list)
                or not 1 <= len(ids) <= 5000
                or len(set(ids)) != len(ids)
                or any(not isinstance(i, str) or not i.startswith("research:") for i in ids)
            ):
                raise ValueError("research_capture_reference_invalid")
            checked = datetime.fromisoformat(row.payload["checked_at"])
            at = _utc(row.ts_ingest)
            if checked.tzinfo is None or checked.utcoffset() is None or checked > at:
                raise ValueError("research_capture_clock_invalid")
            # Reused A after A->B->A is a new capture of old immutable facts.
            headers = (
                await session.execute(
                    select(
                        EventStore.event_id,
                        EventStore.event_type,
                        EventStore.source,
                        indexed_event_text("asset").label("asset"),
                        indexed_event_text("metric").label("metric"),
                        EventStore.ts_ingest,
                        EventStore.ts_event,
                    ).where(EventStore.event_id.in_(ids))
                )
            ).all()
            # Only the primary-key predicate selects rows. Header validation
            # cannot turn this bounded ID set into a historical metric scan.
            if len(headers) != len(ids) or any(
                h.event_type != EVENT_TYPE
                or h.source != "coinglass"
                or h.asset != asset
                or h.metric != metric
                or max(_utc(h.ts_ingest), _utc(h.ts_event)) > at
                for h in headers
            ):
                raise ValueError("research_capture_reference_incomplete")
            capture = {
                "attempt_id": row.event_id,
                "recorded_at": at,
                "fact_ids": ids,
                "degraded": index > 0,
            }
            if not await captured_records(
                session, capture=capture, asset=asset, metric=metric, as_of=as_of
            ):
                raise ValueError("research_capture_reference_empty")
            return capture
        except (ValueError, TypeError, KeyError):
            continue
    if rows:
        raise ValueError("research_capture_no_verified_head_within_8")
    return None


async def captured_records(session, *, capture, asset, metric, as_of, event_at=None):
    query = select(EventStore).where(
        EventStore.event_type == EVENT_TYPE,
        EventStore.source == "coinglass",
        indexed_event_text("asset") == asset,
        indexed_event_text("metric") == metric,
        EventStore.event_id.in_(capture["fact_ids"]),
        EventStore.ts_event <= as_of,
        EventStore.ts_ingest <= as_of,
    )
    if event_at is not None:
        query = query.where(EventStore.ts_event == event_at)
    rows = (
        await session.scalars(
            query.order_by(
                EventStore.ts_event.desc(),
                EventStore.ts_ingest.desc(),
                EventStore.event_id,
            ).limit(2)
        )
    ).all()
    records = []
    for row in rows:
        record = _record(row)
        fact = record.fact
        if (
            row.schema_version != 1
            or row.partition_key != f"research:{asset}:{fact.family}"
            or (fact.asset, fact.metric, fact.source) != (asset, metric, "coinglass")
            or fact.family != ("etf" if metric == "etf_net_flow_daily" else "leverage")
            or fact_identity(fact) != row.event_id
            or fact.event_time != _utc(row.ts_event)
            or event_at is not None
            and fact.event_time != event_at
            or fact.available_at > record.recorded_at
            or max(record.recorded_at, fact.event_time) > capture["recorded_at"]
        ):
            raise ValueError("research_window_stored_fact_invalid")
        records.append(record)
    if len(records) == 2 and records[0].fact.event_time == records[1].fact.event_time:
        raise ValueError("research_capture_ambiguous_revision")
    return records


async def bucket_record(session, *, capture, asset, metric, event_at, as_of):
    records = await captured_records(
        session, capture=capture, asset=asset, metric=metric, event_at=event_at, as_of=as_of
    )
    return records[0] if records else None


async def capture_attempt_ids(session, *, asset, slot, as_of):
    """Protect all bounded candidate receipts consulted by capture selection."""
    query = select(EventStore.event_id).where(
        EventStore.event_type == "research.source_attempt.v1",
        EventStore.partition_key == f"research:availability:coinglass:{asset}:{slot}",
        EventStore.ts_ingest <= as_of,
        EventStore.ts_event <= as_of,
    )
    order = (EventStore.ts_ingest.desc(), EventStore.event_id)
    ready = await session.scalars(
        query.where(EventStore.payload["status"].as_string() == "ready").order_by(*order).limit(8)
    )
    latest = await session.scalar(query.order_by(*order).limit(1))
    return tuple(sorted(set(ready.all()) | ({latest} if latest else set())))


async def source_candidate_ids(session, *, source, as_of, event_clock=False):
    """Mirror the bounded LKG read: eight successes and the latest failure/check."""
    query = select(EventStore.event_id).where(
        EventStore.event_type == "research.source_attempt.v1",
        EventStore.partition_key == f"research:availability:{source}",
        EventStore.ts_ingest <= as_of,
    )
    if event_clock:
        query = query.where(EventStore.ts_event <= as_of)
    order = (EventStore.ts_ingest.desc(), EventStore.event_id)
    ready = await session.scalars(
        query.where(EventStore.payload["status"].as_string() == "ready").order_by(*order).limit(8)
    )
    latest = await session.scalar(query.order_by(*order).limit(1))
    return tuple(sorted(set(ready.all()) | ({latest} if latest else set())))
