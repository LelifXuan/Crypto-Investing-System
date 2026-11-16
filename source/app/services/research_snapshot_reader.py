"""Validate disposable heads against immutable publications without repairing on read."""

import logging
from datetime import datetime, timezone

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.market_repository import MarketRepository
from app.schemas.research_price import ResearchPriceSnapshot

PRICE_EVENT = "research.price_snapshot.v1"
RECOVERY_CANDIDATES = 8
logger = logging.getLogger("uvicorn.error")


def utc(value):
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def publication(row, *, series=None):
    """The payload may not change its immutable identity, market or known-time clock."""
    snapshot = ResearchPriceSnapshot.model_validate(row.payload)
    if (
        row.event_type != PRICE_EVENT
        or row.schema_version != 1
        or row.source != "okx"
        or snapshot.snapshot_id != row.event_id
        or row.partition_key != f"research-price:{snapshot.analysis.series.key}"
        or series is not None
        and snapshot.analysis.series != series
        or utc(row.ts_ingest) != snapshot.published_at
        or snapshot.published_at < snapshot.analysis.calculated_at
    ):
        raise ValueError("research_publication_identity_invalid")
    return snapshot


def metadata(row):
    if not isinstance(row.meta_json, dict):
        raise ValueError("research_price_cache_metadata_invalid")
    result = {
        key: row.meta_json[key]
        for key in ("last_checked_at", "last_full_refresh_at", "change_attempt_id")
        if key in row.meta_json
    }
    for key in ("last_checked_at", "last_full_refresh_at"):
        if key in result:
            value = result[key]
            if not isinstance(value, str):
                raise ValueError("research_price_cache_metadata_invalid")
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("research_price_cache_metadata_invalid")
    if result.get("change_attempt_id") is not None and not isinstance(
        result["change_attempt_id"], str
    ):
        raise ValueError("research_price_cache_metadata_invalid")
    result["expires_at"] = utc(row.expires_at).isoformat() if row.expires_at else None
    return result


async def read_head(session, series, cache_key):
    known_at = datetime.now(timezone.utc)
    row = await MarketRepository(session).get_page_snapshot_cache(cache_key)
    failure = "research_price_cache_missing"
    if row is not None:
        failure = "research_price_cache_invalid"
        try:
            cached = ResearchPriceSnapshot.model_validate(row.payload_json)
            fact = await session.get(EventStore, cached.snapshot_id)
            if fact is not None:
                canonical = publication(fact, series=series)
                if canonical.published_at > known_at:
                    raise ValueError("research_publication_not_yet_known")
                if cached != canonical:
                    raise ValueError("research_price_cache_payload_mismatch")
                return canonical, metadata(row)
        except (ValueError, TypeError):
            pass
    # An input correction may intentionally return the head to an older immutable
    # ID. Recover the last successful transition before sorting by first publish.
    attempts = await session.scalars(
        select(EventStore)
        .where(
            EventStore.event_type == "research.source_attempt.v1",
            EventStore.partition_key == f"research:availability:{series.key}",
            EventStore.ts_ingest <= known_at,
        )
        .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
        .limit(RECOVERY_CANDIDATES)
    )
    for attempt in attempts:
        payload = attempt.payload
        identity = payload.get("snapshot_id") if isinstance(payload, dict) else None
        if (
            attempt.source != series.key
            or attempt.schema_version != 1
            or not isinstance(payload, dict)
            or payload.get("status") != "ready"
            or not isinstance(identity, str)
            or len(identity) != 79
        ):
            continue
        fact = await session.get(EventStore, identity)
        if fact is None:
            continue
        try:
            recovered = publication(fact, series=series)
            if recovered.published_at > utc(attempt.ts_ingest):
                continue
        except (ValueError, TypeError):
            continue
        logger.warning("research price head recovered %s code=%s", series.key, failure)
        return recovered, {
            "expires_at": None,
            "cache_error_code": failure,
            "change_attempt_id": attempt.event_id,
        }
    # Bounded partition/index fallback for historical imports without transition
    # records: no calculation, external request or database mutation.
    rows = await session.scalars(
        select(EventStore)
        .where(
            EventStore.event_type == PRICE_EVENT,
            EventStore.partition_key == f"research-price:{series.key}",
            EventStore.ts_ingest <= known_at,
        )
        .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
        .limit(RECOVERY_CANDIDATES)
    )
    for fact in rows:
        try:
            recovered = publication(fact, series=series)
        except (ValueError, TypeError):
            continue
        logger.warning("research price head recovered %s code=%s", series.key, failure)
        return recovered, {"expires_at": None, "cache_error_code": failure}
    if row is not None:
        logger.warning("research price head unavailable %s code=%s", series.key, failure)
        return None, {"cache_error_code": failure}
    return None, {}
