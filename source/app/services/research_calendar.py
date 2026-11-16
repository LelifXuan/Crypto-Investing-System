"""Read the versioned local official calendar without DB writes or network IO.

This is a schedule projection, never a release feed. Known-time filtering uses
the recorded verification clock. A date-only FOMC meeting must not become a
fabricated midnight announcement or an intraday risk gate.
"""

import hashlib
import json
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.core.macro_provenance import MACRO_PROVENANCE_VERSION, verified_schedule
from app.schemas.research_calendar import (
    ResearchCalendarCoverage,
    ResearchCalendarEvent,
    ResearchCalendarView,
)
from app.services.macro_calendar import SCHEDULE_PATH

KEYS = {"us_cpi", "us_ppi", "us_nfp", "fomc"}


def research_calendar(*, as_of=None, now=None, path: Path = SCHEDULE_PATH):
    now = now or datetime.now(UTC)
    cutoff = as_of or now
    if cutoff.tzinfo is None or cutoff.utcoffset() is None or cutoff > now:
        raise ValueError("research_calendar_cutoff_not_known")
    cutoff = cutoff.astimezone(UTC)
    raw = path.read_bytes()
    if len(raw) > 50000:
        raise ValueError("research_calendar_source_too_large")
    source_text = raw.decode("utf-8")
    document = json.loads(source_text)
    if document.get("schema_version") != 1 or len(document.get("sources", [])) != 4:
        raise ValueError("research_calendar_source_invalid")
    all_events, coverage, seen, known_sources = [], [], set(), []
    for source in document["sources"]:
        known = datetime.fromisoformat(source["verified_at"])
        if known.tzinfo is None or known.utcoffset() is None:
            raise ValueError("research_calendar_source_clock_invalid")
        provenance = {
            "version": MACRO_PROVENANCE_VERSION,
            "schedule_verified": True,
            "schedule_source": source["source_url"],
            "verified_at": source["verified_at"],
            "retrieval_method": source["retrieval_method"],
        }
        if not verified_schedule({"provenance": provenance}):
            raise ValueError("research_calendar_source_unverified")
        zone = ZoneInfo(source["timezone"])
        rows = source["events"]
        if not 1 <= len(rows) <= 200:
            raise ValueError("research_calendar_source_rows_invalid")
        keys = {row["event_key"] for row in rows}
        if len(keys) != 1 or not keys <= KEYS or keys & seen:
            raise ValueError("research_calendar_source_family_invalid")
        seen.update(keys)
        if known > cutoff:
            continue
        known_sources.append(source)
        dates = []
        for row in rows:
            day = datetime.fromisoformat(row["local_date"]).date()
            dates.append(day)
            start = datetime.combine(day, time(), tzinfo=zone).astimezone(UTC)
            end = datetime.combine(day + timedelta(days=1), time(), tzinfo=zone).astimezone(UTC)
            precision = row.get("time_precision", "minute")
            scheduled = (
                datetime.fromisoformat(row["local_date"] + "T" + row["local_time"])
                .replace(tzinfo=zone)
                .astimezone(UTC)
                if precision == "minute"
                else None
            )
            identity = f"{source['provider']}:{row['event_key']}:{row['local_date']}"
            all_events.append(
                ResearchCalendarEvent(
                    identity="calendar-event:" + hashlib.sha256(identity.encode()).hexdigest(),
                    event_key=row["event_key"],
                    title=row["title"],
                    source_url=source["source_url"],
                    available_at=known,
                    local_date=day,
                    timezone=source["timezone"],
                    time_precision=precision,
                    scheduled_at=scheduled,
                    local_day_start=start,
                    local_day_end=end,
                    status="scheduled" if cutoff < (scheduled or end) else "awaiting_release",
                    reference_month=row.get("reference_month"),
                )
            )
        coverage.append(
            ResearchCalendarCoverage(
                event_key=next(iter(keys)),
                source_url=source["source_url"],
                available_at=known,
                first_local_date=min(dates),
                last_local_date=max(dates),
                scheduled_count=len(rows),
            )
        )
    # The nearest future event remains useful even if farther than 14 days.
    # Do not turn an empty bounded window into "no macro risk".
    all_events.sort(key=lambda event: (event.scheduled_at or event.local_day_start, event.identity))
    selected = [
        event
        for event in all_events
        if (event.scheduled_at or event.local_day_end) >= cutoff - timedelta(days=2)
        and (event.scheduled_at or event.local_day_start) <= cutoff + timedelta(days=14)
    ]
    if not selected:
        future = [e for e in all_events if (e.scheduled_at or e.local_day_end) >= cutoff]
        selected = future[:1]
    # Do not leak later-verified source rows into a historical captured input.
    # Retain the original bytes when the whole packaged version was known.
    source_text = (
        source_text
        if len(known_sources) == 4
        else (
            json.dumps({**document, "sources": known_sources}, ensure_ascii=False, sort_keys=True)
            if known_sources
            else ""
        )
    )
    digest = hashlib.sha256(source_text.encode()).hexdigest()
    return ResearchCalendarView(
        calendar_id="research-calendar:" + digest,
        source_digest=digest,
        source_text=source_text if coverage else "",
        as_of=cutoff,
        status="schedule_only" if coverage else "not_known",
        events=selected[:12],
        coverage=sorted(coverage, key=lambda c: c.event_key),
        truncated=len(selected) > 12,
    )
