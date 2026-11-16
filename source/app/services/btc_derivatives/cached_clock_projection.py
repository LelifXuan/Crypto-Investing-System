"""Old construction times are not new observations. All changes are read-only."""

from copy import deepcopy

from app.services.btc_derivatives.snapshot_clock import (
    OPTION_FIELDS,
    PERP_FIELDS,
    SNAPSHOT_CLOCK_VERSION,
    chart_clock,
    finite,
    latest,
    snapshot_clock,
)

LEGACY_CLOCK_REASON = "legacy_btc_observation_clock_unverified"


def quarantine_snapshot_clock(envelope):
    valid_time = latest([envelope.data_timestamp]) is not None
    known_missing = envelope.data_timestamp is None and envelope.snapshot_state != "live"
    if envelope.data_clock_version == SNAPSHOT_CLOCK_VERSION and (valid_time or known_missing):
        return envelope
    present = (
        any(any(finite(getattr(row, field)) for field in OPTION_FIELDS) for row in envelope.options)
        or any(any(finite(getattr(row, field)) for field in PERP_FIELDS) for row in envelope.perps)
        or bool(envelope.price_oi_windows)
    )
    envelope.data_timestamp = snapshot_clock(
        options=envelope.options, perps=envelope.perps, windows=envelope.price_oi_windows
    )
    envelope.data_clock_version = SNAPSHOT_CLOCK_VERSION
    if present:
        envelope.snapshot_state = "stale"
        if LEGACY_CLOCK_REASON not in envelope.missing_reasons:
            envelope.missing_reasons.append(LEGACY_CLOCK_REASON)
    return envelope


def project_cached_clock(payload):
    valid_time = latest([payload.get("data_timestamp")]) is not None
    known_missing = (
        payload.get("data_timestamp") is None and payload.get("snapshot_state") != "live"
    )
    if payload.get("data_clock_version") == SNAPSHOT_CLOCK_VERSION and (
        valid_time or known_missing
    ):
        return payload, False
    result = deepcopy(payload)
    futures = result.get("futures") or {}
    rows = futures.get("rows") or []
    pair = futures.get("price_oi")
    observed = snapshot_clock(perps=rows, windows=[pair] if isinstance(pair, dict) else [])
    result["data_timestamp"] = observed.isoformat() if observed else None
    result["data_clock_version"] = SNAPSHOT_CLOCK_VERSION
    # Public option-chain rows don't contain original input clocks. Keep their
    # numbers without inventing a timestamp from generated_at or another venue.
    for area in ("futures", "options"):
        for key, chart in (result.get(area, {}).get("charts") or {}).items():
            if key == "leverage_pressure_timeline":
                continue  # Its native history already owns its own field clocks.
            at = chart_clock(key, chart, perps=rows)
            chart.setdefault("metadata", {})["updated_at"] = at.isoformat() if at else None
    result["snapshot_state"] = "stale"
    return result, True
