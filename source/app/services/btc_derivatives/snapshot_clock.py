"""Observation clocks, independent of page construction and archive capture."""

from datetime import datetime, timedelta, timezone
from math import isfinite

from app.services.btc_derivatives.perpetual_contract import get

SNAPSHOT_CLOCK_VERSION = "btc-source-clock.v1"
PERP_FIELDS = {
    "mark_price",
    "index_price",
    "native_open_interest",
    "open_interest_usd",
    "open_interest_quote",
    "volume_24h_usd",
    "volume_24h_quote",
    "funding_rate",
    "basis_pct",
    "annualized_basis_pct",
}
OPTION_FIELDS = {
    "native_bid",
    "native_ask",
    "native_mark",
    "index_price",
    "bid",
    "ask",
    "mid",
    "mark_price",
    "underlying_price",
    "iv",
    "delta",
    "open_interest",
}


def clock(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.astimezone(timezone.utc)


def finite(value):
    try:
        return value is not None and not isinstance(value, bool) and isfinite(float(value))
    except (ValueError, TypeError, OverflowError):
        return False


def latest(values, *, as_of=None):
    cutoff = clock(as_of) or datetime.now(timezone.utc)
    valid = [
        at for value in values if (at := clock(value)) and at <= cutoff + timedelta(seconds=30)
    ]
    return max(valid, default=None)


def option_clock(rows, *, as_of=None, iv_only=False):
    if iv_only:
        return latest(
            [
                at
                for row in rows
                if finite(get(row, "iv"))
                for at in (
                    get(row, "valuation_at")
                    or get(row, "observed_at")
                    or get(row, "provider_timestamp"),
                    get(row, "price_reference_at"),
                )
            ],
            as_of=as_of,
        )
    return latest(
        [
            get(row, "observed_at") or get(row, "provider_timestamp")
            for row in rows
            if any(finite(get(row, field)) for field in OPTION_FIELDS)
        ],
        as_of=as_of,
    )


def perp_clock(rows, *, fields=None, include_retained=True, as_of=None):
    values = []
    for row in rows:
        times, sources = get(row, "field_timestamps", {}), get(row, "field_sources", {})
        retained = get(row, "retained_fields", {})
        for field in fields or PERP_FIELDS:
            if not finite(get(row, field)) or not include_retained and field in retained:
                continue
            value = times.get(field)
            # Old normalized mark timestamps are native. A REST row's generic
            # timestamp may instead be normalization time, so never use it here.
            if value is None and field == "mark_price" and field not in sources:
                value = get(row, "provider_timestamp")
            values.append(value)
            if field == "basis_pct":
                values.append(times.get("index_price"))
    return latest(values, as_of=as_of)


def snapshot_clock(*, options=(), perps=(), windows=(), as_of=None):
    return latest(
        [
            option_clock(options, as_of=as_of),
            perp_clock(perps, as_of=as_of),
            *(get(row, "end_at") for row in windows),
        ],
        as_of=as_of,
    )


def chart_clock(chart_id, chart, *, options=(), perps=(), history=(), as_of=None):
    if chart_id == "exchange_crowding_snapshot":
        return perp_clock(
            perps,
            fields={
                "open_interest_usd",
                "open_interest_quote",
                "native_open_interest",
                "funding_rate",
                "basis_pct",
            },
            include_retained=False,
            as_of=as_of,
        )
    if chart_id == "term_structure":
        return latest(
            [
                option_clock(options, as_of=as_of, iv_only=True),
                perp_clock(
                    perps,
                    fields={"basis_pct", "annualized_basis_pct"},
                    include_retained=False,
                    as_of=as_of,
                ),
            ],
            as_of=as_of,
        )
    if chart_id in {"key_levels_history", "options_risk_premium_history"}:
        times = [row.get("timestamp") for row in history]
        if chart_id == "key_levels_history" and chart.get("metadata", {}).get("expiry_anchors"):
            times.append(option_clock(options, as_of=as_of))
        return latest(times, as_of=as_of)
    return option_clock(options, as_of=as_of)
