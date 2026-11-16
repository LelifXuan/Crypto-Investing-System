"""Current calendar time enrichment, separate from immutable research inputs.

The packaged v1 research schedule remains replayable. This read-only display
projection adds the subsequently verified Fed statement time; no release value,
expectation or historical decision is inferred from a publication schedule.
"""

from copy import deepcopy
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.core.macro_provenance import verified_schedule
from app.services.macro_calendar import SCHEDULE_PATH

TIME_SOURCE = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20250905a.htm"
VERIFIED_AT = "2026-10-21T08:59:52+00:00"
DISPLAY_VERSION = "fed-statement-time-display-v1"


def calendar_display(items: list[dict], *, now: datetime | None = None) -> list[dict]:
    import json

    clock = now or datetime.now(UTC)
    # Only dates in the independently verified official meeting calendar qualify.
    schedule = json.loads(SCHEDULE_PATH.read_text(encoding="utf-8"))
    dates = {
        row["local_date"]
        for source in schedule["sources"]
        if source["provider"] == "federal_reserve"
        for row in source["events"]
        if row["event_key"] == "fomc"
    }
    result = deepcopy(items)
    for item in result:
        # SQLite drops tzinfo on hydration. Stored calendar timestamps are UTC,
        # never the browser's timezone; serialize that explicitly for every row.
        stored_time = datetime.fromisoformat(str(item["scheduled_at"]).replace("Z", "+00:00"))
        if stored_time.tzinfo is None:
            stored_time = stored_time.replace(tzinfo=UTC)
        item["scheduled_at"] = stored_time.astimezone(UTC).isoformat()
        payload = item.get("payload_json") or {}
        day = payload.get("local_date")
        if (
            item.get("event_key") != "fomc"
            or day not in dates
            or not verified_schedule(payload)
            or payload.get("provenance", {}).get("time_precision") != "date"
            or clock < datetime.fromisoformat(VERIFIED_AT)
        ):
            continue
        statement = (
            datetime.fromisoformat(day + "T14:00")
            .replace(tzinfo=ZoneInfo("America/New_York"))
            .astimezone(UTC)
        )
        payload["display_schedule"] = {
            "version": DISPLAY_VERSION,
            "original_scheduled_at": item["scheduled_at"],
            "original_time_precision": "date",
            "time_source": TIME_SOURCE,
            "verified_at": VERIFIED_AT,
        }
        payload["provenance"]["time_precision"] = "minute"
        item["payload_json"] = payload
        item["scheduled_at"] = statement.isoformat()
        item["title"] = f"FOMC 利率决议（{day}）"
        if item.get("status") != "released":
            item["status"] = "scheduled" if statement > clock else "awaiting_release"
    return result
