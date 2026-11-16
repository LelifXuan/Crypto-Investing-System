"""Versioned reported future supply, independent of paid API/chain observations."""

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchSupplySchedule

EVENT_TYPE = "research.supply_schedule.v1"

# Owner-supplied fixed calendar. Ship with the application so a fresh database,
# missing API credentials or failed live supply collection cannot hide it.
# These are scheduled quantities, independent of actual claims or sales.
BUILTIN_HYPE_SCHEDULE = ResearchSupplySchedule(
    source_url="https://tokenomist.ai/hyperliquid/supply-analytics",
    source_document_sha256="061723ead295f3173d2faffd7d56feb4dde9b38526bd7637c1f436982032b137",
    observed_at=datetime(2026, 10, 19, 10, 10, 40, 124182, tzinfo=timezone.utc),
    nodes=(
        {"scheduled_date": "2026-11-06", "quantity": "9920000"},
        {"scheduled_date": "2026-12-06", "quantity": "9920000"},
        {"scheduled_date": "2027-01-06", "quantity": "9920000"},
        {"scheduled_date": "2027-02-06", "quantity": "9920000"},
        {"scheduled_date": "2027-03-06", "quantity": "9920000"},
        {"scheduled_date": "2027-04-06", "quantity": "9920000"},
        {"scheduled_date": "2027-05-06", "quantity": "9920000"},
        {"scheduled_date": "2027-06-06", "quantity": "9920000"},
        {"scheduled_date": "2027-07-06", "quantity": "9920000"},
        {"scheduled_date": "2027-08-06", "quantity": "9920000"},
        {"scheduled_date": "2027-09-06", "quantity": "9920000"},
        {"scheduled_date": "2027-10-06", "quantity": "9920000"},
        {"scheduled_date": "2027-11-06", "quantity": "7380000"},
    ),
)


def schedule_id(schedule):
    content = schedule.model_dump(mode="json", exclude={"observed_at"})
    return (
        "supply-schedule:"
        + hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    )


async def published_schedule(session, *, as_of):
    if as_of.tzinfo is None:
        raise ValueError("schedule cutoff requires timezone")
    # The configured calendar takes precedence over provider/imported calendars.
    # Keep earlier replay cutoffs free of information not yet supplied then.
    if as_of >= BUILTIN_HYPE_SCHEDULE.observed_at:
        return BUILTIN_HYPE_SCHEDULE
    row = (
        await session.execute(
            select(EventStore)
            .where(
                EventStore.event_type == EVENT_TYPE,
                EventStore.partition_key == "research:HYPE:planned_supply",
                EventStore.ts_ingest <= as_of,
            )
            .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    schedule = ResearchSupplySchedule.model_validate(row.payload)
    if schedule.observed_at > as_of or schedule.observed_at != _utc(row.ts_ingest):
        raise ValueError("stored_schedule_clock_mismatch")
    return schedule


async def import_schedule(database, documents, nodes, image, *, observed_at=None):
    # Caller supplies the actual captured document; no automatic transcription,
    # official-whitepaper certification, past claims or USD valuation invented.
    observed_at = observed_at or datetime.now(timezone.utc)
    digest = documents.put(image)
    schedule = ResearchSupplySchedule(
        source_url="https://tokenomist.ai/hyperliquid/supply-analytics",
        source_document_sha256=digest,
        observed_at=observed_at,
        nodes=nodes,
    )
    if schedule.observed_at > datetime.now(timezone.utc):
        raise ValueError("schedule observation is in future")
    identity = schedule_id(schedule)
    async with database.writer_session() as session:
        old = await session.get(EventStore, identity)
        if old is None:
            session.add(
                EventStore(
                    event_id=identity,
                    event_type=EVENT_TYPE,
                    schema_version=1,
                    source="tokenomist_user_capture",
                    partition_key="research:HYPE:planned_supply",
                    idempotency_key=identity,
                    ts_event=schedule.observed_at,
                    ts_ingest=schedule.observed_at,
                    payload=schedule.model_dump(mode="json"),
                )
            )
        else:
            existing = ResearchSupplySchedule.model_validate(old.payload)
            if schedule_id(existing) != identity or old.event_type != EVENT_TYPE:
                raise ValueError("immutable_schedule_conflict")
            return existing
    return schedule
