"""Bounded source-partition reads follow actual successful capture references."""

import re
from datetime import datetime, timedelta

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _record, _utc
from app.services.research_liquidity_parser import SOURCE


def attempt_payload(row, market, kind, as_of):
    """A malformed newest receipt is a source failure, not a successful empty read."""
    payload = row.payload
    if not isinstance(payload, dict):
        raise ValueError("liquidity_attempt_metadata_invalid")
    checked = datetime.fromisoformat(payload["checked_at"])
    if (
        checked.tzinfo is None
        or checked.utcoffset() is None
        or checked > min(as_of, _utc(row.ts_ingest))
        or row.source != market.source_key(kind)
        or payload.get("market") != market.model_dump()
        or payload.get("kind") != kind
        or payload.get("status") not in {"ready", "source_unavailable"}
    ):
        raise ValueError("liquidity_attempt_metadata_invalid")
    return {**payload, "attempt_id": row.event_id}


async def captured_record(session, row, market, kind, as_of):
    payload = attempt_payload(row, market, kind, as_of)
    identities = payload.get("fact_ids")
    if payload["status"] != "ready" or not isinstance(identities, list) or len(identities) != 1:
        raise ValueError("liquidity_publication_reference_invalid")
    stored = await session.get(EventStore, identities[0])
    if stored is None or stored.event_type != "research.evidence.v1" or stored.source != SOURCE:
        raise ValueError("liquidity_publication_reference_invalid")
    record = _record(stored)
    fact = record.fact
    checked = datetime.fromisoformat(payload["checked_at"])
    required = (
        {
            "best_bid",
            "best_ask",
            "bid_capture_edge",
            "ask_capture_edge",
            "large_bid_price",
            "large_ask_price",
            "large_bid_quote_usdt",
            "large_ask_quote_usdt",
        }
        if kind == "book"
        else {"buy_quote_usdt", "sell_quote_usdt", "signed_quote_usdt"}
    )
    if (
        (fact.asset, fact.source, fact.metric, fact.family, fact.formula_version, fact.unit)
        != (
            market.asset,
            SOURCE,
            market.metric(kind),
            "orderbook",
            "okx-liquidity-v1",
            "USDT_and_base_currency",
        )
        or fact.metadata.get("market") != market.model_dump()
        or fact.metadata.get("input_document") != payload.get("input_document")
        or re.fullmatch(r"[0-9a-f]{64}", str(payload.get("input_document"))) is None
        or not required <= set(fact.values)
        or max(fact.event_time, fact.available_at, record.recorded_at) > checked
    ):
        raise ValueError("liquidity_publication_scope_or_clock_invalid")
    return record


def attempts_query(market, kind, as_of):
    return select(EventStore).where(
        EventStore.event_type == "research.source_attempt.v1",
        EventStore.partition_key == f"research:availability:{market.source_key(kind)}",
        EventStore.ts_ingest <= as_of,
    )


async def liquidity_publication(session, market, kind, *, as_of):
    query = attempts_query(market, kind, as_of)
    newest = await session.scalar(
        query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id).limit(1)
    )
    latest = None
    if newest:
        try:
            latest = attempt_payload(newest, market, kind, as_of)
        except (ValueError, KeyError, TypeError, AttributeError):
            latest = {
                "attempt_id": newest.event_id,
                "checked_at": _utc(newest.ts_ingest).isoformat(),
                "status": "source_unavailable",
                "error_code": "liquidity_attempt_metadata_invalid",
            }
    # Skip failures in SQL: repeated failures cannot evict the last good head.
    heads = list(
        (
            await session.scalars(
                query.where(EventStore.payload["status"].as_string() == "ready")
                .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
                .limit(8)
            )
        ).all()
    )
    for row in heads:
        try:
            record = await captured_record(session, row, market, kind, as_of)
            return record, latest
        except (ValueError, KeyError, TypeError, AttributeError):
            if latest and latest["status"] == "ready" and latest["attempt_id"] == row.event_id:
                latest = {
                    **latest,
                    "status": "source_unavailable",
                    "error_code": "liquidity_publication_invalid",
                }
    return None, latest


async def liquidity_records(session, market, kind, *, as_of, limit=8, recent=False):
    if as_of.tzinfo is None or not 1 <= limit <= 8:
        raise ValueError("liquidity_read_scope_invalid")
    query = attempts_query(market, kind, as_of).where(
        EventStore.payload["status"].as_string() == "ready"
    )
    if recent:
        query = query.where(EventStore.ts_ingest >= as_of - timedelta(minutes=15))
    rows = (
        await session.scalars(
            query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id).limit(32)
        )
    ).all()
    output = []
    seen = set()
    for row in rows:
        try:
            record = await captured_record(session, row, market, kind, as_of)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        fact = record.fact
        if recent and fact.event_time < as_of - timedelta(minutes=15):
            continue
        if fact.source_event_id not in seen:
            output.append(record)
            seen.add(fact.source_event_id)
        if len(output) == limit:
            break
    return tuple(output)
