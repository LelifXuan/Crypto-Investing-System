"""Bounded curated-release receipts in the existing append-only event store."""

import hashlib
import json

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _record, _utc
from app.schemas.research_macro_import import MacroReleaseReceipt

EVENT_TYPE = "research.source_attempt.v1"


def import_identity(packet):
    # Reobservation does not move the system's first-known clock. Changed report
    # text, coverage, value or locator creates an explicit new immutable revision.
    value = packet.model_dump(mode="json", exclude={"observed_at"})
    value["measures"] = sorted(value["measures"], key=lambda measure: measure["metric"])
    digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    return "research-macro-import:" + digest


def source_key(release):
    return f"macro_agent:bls:{release}"


def receipt_record(row):
    receipt = MacroReleaseReceipt.model_validate(row.payload)
    if (
        row.event_type != EVENT_TYPE
        or row.event_id != receipt.import_id
        or row.idempotency_key != receipt.import_id
        or row.source != source_key(receipt.release)
        or row.partition_key != f"research:availability:{row.source}"
        or _utc(row.ts_event) != receipt.recorded_at
        or _utc(row.ts_ingest) != receipt.recorded_at
    ):
        raise ValueError("macro_release_receipt_invalid")
    return receipt


async def get_receipt(session, identity):
    row = await session.get(EventStore, identity)
    return receipt_record(row) if row else None


async def append_receipt(session, receipt):
    session.add(
        EventStore(
            event_id=receipt.import_id,
            event_type=EVENT_TYPE,
            schema_version=1,
            source=source_key(receipt.release),
            partition_key=f"research:availability:{source_key(receipt.release)}",
            idempotency_key=receipt.import_id,
            ts_event=receipt.recorded_at,
            ts_ingest=receipt.recorded_at,
            payload=receipt.model_dump(mode="json"),
        )
    )
    await session.flush()


async def receipts(session, release, cutoff, month):
    query = select(EventStore).where(
        EventStore.event_type == EVENT_TYPE,
        EventStore.partition_key == f"research:availability:{source_key(release)}",
        EventStore.ts_ingest <= cutoff,
    )
    if month is not None:
        query = query.where(EventStore.payload["reference_month"].as_string() == month)
    return (
        await session.scalars(
            query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id).limit(8)
        )
    ).all()


async def fact_records(session, identities):
    records = []
    for identity in identities:
        row = await session.get(EventStore, identity)
        if row is None:
            records.append(None)
            continue
        record = _record(row)
        if (
            row.event_type != "research.evidence.v1"
            or row.source != record.fact.source
            or row.partition_key != "research:GLOBAL:macro"
            or row.idempotency_key != identity
            or _utc(row.ts_event) != record.fact.event_time
        ):
            raise ValueError("macro_release_fact_identity_invalid")
        records.append(record)
    return tuple(records)
