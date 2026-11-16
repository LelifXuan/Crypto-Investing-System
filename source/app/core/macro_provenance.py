"""Trust boundaries for macro schedules, release facts and survey expectations.

A publication date becoming past never proves a release occurred. A current
timeseries revision is not the number investors saw at the original release.
Keep those facts separate, and leave unverifiable historical seed rows intact
for audit while excluding them from research reads.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

MACRO_PROVENANCE_VERSION = "macro-trust-v1"
OFFICIAL_SCHEDULE_HOSTS = {"www.bls.gov", "bls.gov", "www.federalreserve.gov"}
LEGACY_EVENT_KEYS = {"us_cpi", "us_nfp", "ism_mfg", "ism_srv", "fomc"}


def _timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def verified_schedule(payload: dict[str, Any] | None) -> bool:
    provenance = (payload or {}).get("provenance") or {}
    source = str(provenance.get("schedule_source") or "")
    return (
        provenance.get("schedule_verified") is True
        and urlparse(source).scheme == "https"
        and urlparse(source).hostname in OFFICIAL_SCHEDULE_HOSTS
        and _timestamp(provenance.get("verified_at")) is not None
    )


def verified_field(payload: dict[str, Any] | None, field: str) -> bool:
    provenance = (payload or {}).get("provenance") or {}
    evidence = provenance.get(field) or {}
    return (
        evidence.get("verified") is True
        and bool(evidence.get("source"))
        and _timestamp(evidence.get("available_at")) is not None
    )


def safe_event_values(event: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """Project trusted fields without modifying any stored historical record."""
    payload = event.payload_json or {}
    as_of = now or datetime.now(UTC)
    provenance = payload.get("provenance") or {}

    def value_if_available(field: str, value: Any) -> Any:
        available = _timestamp((provenance.get(field) or {}).get("available_at"))
        return value if verified_field(payload, field) and available <= as_of else None

    actual = value_if_available("actual", event.actual_value_num)
    consensus = value_if_available("consensus", event.consensus_value_num)
    previous = value_if_available("previous", event.previous_value_num)
    actual_evidence = (payload.get("provenance") or {}).get("actual") or {}
    # A revised series observation must never be compared with an original
    # pre-release forecast as if it were the original release surprise.
    original_release = actual_evidence.get("kind") == "release_first_print"
    forecast_time = _timestamp((provenance.get("consensus") or {}).get("available_at"))
    actual_time = _timestamp(actual_evidence.get("available_at"))
    surprise = (
        actual - consensus
        if original_release
        and actual is not None
        and consensus is not None
        and forecast_time <= actual_time
        else None
    )
    scheduled = event.scheduled_at
    scheduled = scheduled if scheduled.tzinfo else scheduled.replace(tzinfo=UTC)
    status = (
        "released"
        if actual is not None
        else ("awaiting_release" if scheduled <= as_of else "scheduled")
    )
    return {
        "actual_value_num": actual,
        "consensus_value_num": consensus,
        "previous_value_num": previous,
        "surprise_num": surprise,
        "status": status,
    }


def known_unverified_observation(observation: Any) -> bool:
    """Recognize the old seed-derived observations, not unrelated real series."""
    if getattr(observation, "category", None) != "macro":
        return False
    payload = getattr(observation, "value_json", None) or {}
    source_ref = getattr(observation, "source_ref", None)
    if source_ref == "fomc_calendar":
        return not verified_schedule(payload)
    return (
        source_ref in LEGACY_EVENT_KEYS
        and {"actual", "consensus", "previous", "surprise"}.issubset(payload)
        and not verified_field(payload, "actual")
    )
