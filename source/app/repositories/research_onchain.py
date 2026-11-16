"""Bounded immutable receipt reads, preserving successful A-to-B-to-A heads."""

from sqlalchemy import select

from app.db.models.eventing import EventStore
from app.repositories.research_repository import _record, _utc, fact_identity
from app.schemas.research_onchain import OnchainAttempt


def source_key(asset):
    if asset not in {"BTC", "ETH"}:
        raise ValueError("onchain_asset_not_supported")
    return f"coinmetrics:{asset}"


def attempt_query(asset, as_of):
    return select(EventStore).where(
        EventStore.event_type == "research.source_attempt.v1",
        EventStore.partition_key == f"research:availability:{source_key(asset)}",
        EventStore.ts_ingest <= as_of,
    )


def parsed_attempt(row, asset, as_of):
    attempt = OnchainAttempt.model_validate(row.payload)
    if (
        attempt.asset != asset
        or row.source != source_key(asset)
        or attempt.checked_at != _utc(row.ts_ingest)
        or attempt.checked_at > as_of
    ):
        raise ValueError("onchain_attempt_identity_or_clock_invalid")
    return attempt


async def captured_records(session, row, asset, as_of):
    attempt = parsed_attempt(row, asset, as_of)
    if attempt.status != "ready":
        raise ValueError("onchain_attempt_not_successful")
    records = []
    for identity, digest in zip(attempt.fact_ids, attempt.archive_document_hashes, strict=True):
        stored = await session.get(EventStore, identity)
        if stored is None or stored.event_type != "research.evidence.v1":
            raise ValueError("onchain_fact_reference_missing")
        record = _record(stored)
        fact = record.fact
        if (
            (fact.source, fact.asset, fact.family, fact.metric, fact.formula_version, fact.unit)
            != (
                "coinmetrics",
                asset,
                "onchain",
                "exchange_transfers_daily",
                attempt.parser_version,
                asset,
            )
            or fact.metadata.get("input_document") != digest
            or fact.revision != digest
            or set(fact.values) != {"inflow", "outflow", "net_inflow"}
            or fact_identity(fact) != record.fact_id
            or max(fact.event_time, fact.available_at, record.recorded_at) > attempt.checked_at
        ):
            raise ValueError("onchain_fact_scope_or_clock_invalid")
        records.append(record)
    if len({r.fact.source_event_id for r in records}) != len(records):
        raise ValueError("onchain_duplicate_report_label")
    if {r.fact.event_time for r in records} & {g.report_time for g in attempt.omitted_reports}:
        raise ValueError("onchain_gap_conflicts_with_complete_fact")
    return tuple(sorted(records, key=lambda r: r.fact.event_time, reverse=True)), attempt


async def published_onchain(session, asset, *, as_of, verify=None):
    query = attempt_query(asset, as_of)
    latest = await session.scalar(
        query.order_by(EventStore.ts_ingest.desc(), EventStore.event_id).limit(1)
    )
    status, checked, error = None, None, None
    if latest:
        try:
            payload = parsed_attempt(latest, asset, as_of)
            status, checked, error = payload.status, payload.checked_at, payload.error_code
        except (ValueError, KeyError, TypeError):
            status, checked, error = (
                "source_unavailable",
                _utc(latest.ts_ingest),
                "onchain_attempt_invalid",
            )
    heads = await session.scalars(
        query.where(EventStore.payload["status"].as_string() == "ready")
        .order_by(EventStore.ts_ingest.desc(), EventStore.event_id)
        .limit(8)
    )
    for row in heads:
        try:
            records, attempt = await captured_records(session, row, asset, as_of)
            if verify:
                await verify(records)
            return (
                records,
                row.event_id,
                attempt.checked_at,
                checked,
                error
                or (
                    "onchain_latest_publication_invalid" if status == "source_unavailable" else None
                ),
                attempt.omitted_reports,
            )
        except (ValueError, KeyError, TypeError, OSError):
            if latest and latest.event_id == row.event_id:
                error = "onchain_latest_publication_invalid"
    return (), None, None, checked, error, ()
