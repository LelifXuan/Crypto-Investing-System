"""Official schedule snapshots; seeding is local and never fabricates releases."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.core.macro_provenance import MACRO_PROVENANCE_VERSION, verified_schedule
from app.db.models.market import MacroEventCalendar

SCHEDULE_PATH = (
    Path(__file__).resolve().parents[1] / "monitoring/configs/macro_calendar.official.v1.json"
)


def official_calendar_events(path: Path = SCHEDULE_PATH) -> list[MacroEventCalendar]:
    document = json.loads(path.read_text(encoding="utf-8"))
    events = []
    for source in document["sources"]:
        for row in source["events"]:
            precision = row.get("time_precision", "minute")
            local = datetime.fromisoformat(row["local_date"] + "T" + row.get("local_time", "00:00"))
            scheduled = local.replace(tzinfo=ZoneInfo(source["timezone"])).astimezone(UTC)
            provenance = {
                "version": MACRO_PROVENANCE_VERSION,
                "schedule_verified": True,
                "schedule_source": source["source_url"],
                "verified_at": source["verified_at"],
                "retrieval_method": source["retrieval_method"],
                "time_precision": precision,
            }
            payload = {
                "provenance": provenance,
                "reference_month": row.get("reference_month"),
                "local_date": row["local_date"],
                "timezone": source["timezone"],
                "release_status": "source_unavailable",
                "consensus_status": "source_unavailable",
            }
            if not verified_schedule(payload):
                raise ValueError(
                    "Macro schedule requires an official HTTPS source and verification"
                )
            identity = f"{source['provider']}:{row['event_key']}:{scheduled.isoformat()}"
            event_id = "official_" + hashlib.sha256(identity.encode()).hexdigest()[:24]
            events.append(
                MacroEventCalendar(
                    event_id=event_id,
                    provider_key=source["provider"],
                    event_key=row["event_key"],
                    country_code="US",
                    title=row["title"],
                    scheduled_at=scheduled,
                    importance="high",
                    status="scheduled" if scheduled > datetime.now(UTC) else "awaiting_release",
                    source_ref=source["source_url"],
                    payload_json=payload,
                )
            )
    return events
