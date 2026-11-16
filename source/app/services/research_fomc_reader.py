"""Read and reparse existing immutable facts without any network or writes."""

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.integrations.macro_public_parser import plain
from app.integrations.registered_fomc_parser import registered_policy_fact
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchHistory
from app.schemas.research_fomc import RegisteredFomcRelease

EVENT = "macro.fomc.release.v1"


def registered_fomc(row, documents, *, as_of):
    as_of = ResearchHistory.aware_utc(as_of)
    raw = row.payload
    result = RegisteredFomcRelease.model_validate(raw)
    identity_payload = {
        k: v for k, v in raw.items() if k not in {"fact_id", "available_at", "recorded_at"}
    }
    canonical = json.dumps(
        identity_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    identity = "fomc-release:" + hashlib.sha256(canonical.encode()).hexdigest()
    if (
        row.event_type != EVENT
        or row.schema_version != 1
        or row.source != "federal_reserve"
        or row.event_id != identity
        or result.fact_id != identity
        or row.partition_key != "macro:fomc:" + str(result.local_date)
        or row.idempotency_key != identity
        or _utc(row.ts_event) != result.published_at
        or _utc(row.ts_ingest) != result.recorded_at
    ):
        raise ValueError("fomc_event_identity_invalid")
    if result.recorded_at > as_of:
        return None
    html = documents.get(result.document_sha256).decode("utf-8")
    current, _ = registered_policy_fact(
        html,
        dict(url=result.source_url, published_at=result.published_at),
        received_at=result.available_at,
    )
    match = re.fullmatch(
        r"https://www\.federalreserve\.gov/newsevents/pressreleases/monetary(\d{8})[a-z]\.htm",
        result.previous_source_url,
    )
    if not match:
        raise ValueError("fomc_previous_identity_invalid")
    previous_time = datetime.strptime(match[1], "%Y%m%d").replace(
        hour=14, tzinfo=ZoneInfo("America/New_York")
    )
    if previous_time >= result.published_at:
        raise ValueError("fomc_previous_clock_invalid")
    old_html = documents.get(result.previous_document_sha256).decode("utf-8")
    previous, _ = registered_policy_fact(
        old_html,
        dict(url=result.previous_source_url, published_at=previous_time),
        received_at=result.available_at,
    )
    if (
        current.values != {"lower": result.lower, "upper": result.upper}
        or previous.values != {"lower": result.previous_lower, "upper": result.previous_upper}
        or current.metadata["action"] != result.action
        or result.source_excerpt not in plain(html).replace("‑", "-").replace("–", "-")
    ):
        raise ValueError("fomc_original_document_mismatch")
    return result


class FomcHistoryService:
    def __init__(self, database, documents, *, clock=None):
        self.database, self.documents = database, documents
        self.clock = clock or (lambda: datetime.now(UTC))

    async def read(self, *, as_of):
        from sqlalchemy import String, cast, func, select

        from app.db.models.eventing import EventStore
        from app.repositories.research_archive_lock import ResearchArchiveError
        from app.schemas.research_fomc import FomcHistoryIssue, FomcHistoryResponse

        as_of = ResearchHistory.aware_utc(as_of)
        if as_of > ResearchHistory.aware_utc(self.clock()):
            raise ValueError("fomc_cutoff_not_known")
        async with self.database.session_factory() as session:
            event_clock, known_clock, bound = (
                EventStore.ts_event,
                EventStore.ts_ingest,
                as_of,
            )
            if session.bind.dialect.name == "sqlite":
                # The one-off v1 migration stored UTC ISO T/+00:00 text;
                # SQLAlchemy otherwise binds a space and no timezone suffix.
                # Normalize spelling in SQL without julianday's loss of us.
                def utc_text(column):
                    return func.replace(
                        func.replace(func.replace(cast(column, String), "T", " "), "+00:00", ""),
                        "Z",
                        "",
                    )

                event_clock, known_clock = utc_text(event_clock), utc_text(known_clock)
                bound = as_of.strftime("%Y-%m-%d %H:%M:%S.%f")
            query = (
                select(EventStore)
                .where(
                    EventStore.event_type == EVENT,
                    known_clock <= bound,
                    event_clock <= bound,
                )
                .order_by(event_clock.desc(), EventStore.event_id)
                .limit(65)
            )
            rows = list((await session.scalars(query)).all())
        records, issues = [], []
        for row in rows[:64]:
            try:
                # Archive decompression and HTML parsing must not block other
                # requests. Validate one bounded history row at a time.
                record = await asyncio.to_thread(registered_fomc, row, self.documents, as_of=as_of)
            except (ValueError, FileNotFoundError, ResearchArchiveError, UnicodeError):
                issues.append(
                    FomcHistoryIssue(
                        fact_id=row.event_id,
                        code="registered_fomc_invalid_or_missing_document",
                    )
                )
            else:
                if record is not None:
                    records.append(record)
        status = (
            "partial"
            if records and issues
            else "invalid"
            if issues
            else "ready"
            if records
            else "missing"
        )
        return FomcHistoryResponse(
            as_of=as_of,
            status=status,
            truncated=len(rows) > 64,
            records=tuple(records),
            issues=tuple(issues),
        )
