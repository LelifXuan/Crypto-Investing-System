"""Native funding facts and a homogeneous 8-hour current-period comparison.

Hourly estimates, accumulated rates, and unknown periods remain readable but
cannot enter the existing 8-hour crowding thresholds. No forward rate scaling
or implied future payment is manufactured here.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from math import isfinite
from statistics import median, pstdev
from typing import Any, Sequence

FUNDING_VERSION = "funding-period.v1"
FUNDING_FIELDS = (
    "funding_rate",
    "funding_period_minutes",
    "funding_rate_kind",
    "funding_settlement_at",
    "funding_contract_version",
)


def native_rate(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def interval_minutes(hours: Any) -> int | None:
    if isinstance(hours, bool) or hours is None:
        return None
    try:
        hours = Decimal(str(hours))
        if not hours.is_finite() or not 0 < hours <= 24:
            return None
        value = hours * 60
        return (
            int(value)
            if value.is_finite() and 0 < value <= 1440 and value == value.to_integral_value()
            else None
        )
    except (InvalidOperation, ValueError, OverflowError):
        return None


def epoch_clock(value: Any) -> datetime | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        value = Decimal(str(value))
        if (
            not value.is_finite()
            or not 0 < value <= 253402300799999
            or value != value.to_integral_value()
        ):
            return None
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(value))
    except (InvalidOperation, ValueError, OverflowError):
        return None


def verified_funding(interval: int | None, kind: str, settlement: datetime | None = None) -> dict:
    return {
        "funding_period_minutes": interval,
        "funding_rate_kind": kind,
        "funding_settlement_at": settlement,
        "funding_contract_version": FUNDING_VERSION,
    }


def _get(row, name, default=None):
    return row.get(name, default) if isinstance(row, dict) else getattr(row, name, default)


def comparable_funding(row) -> bool:
    value = _get(row, "funding_rate")
    try:
        valid = value is not None and not isinstance(value, bool) and isfinite(float(value))
    except (ValueError, TypeError, OverflowError):
        valid = False
    return bool(
        valid
        and not _get(row, "expiry")
        and "funding_rate" not in (_get(row, "retained_fields", {}) or {})
        and _get(row, "funding_contract_version") == FUNDING_VERSION
        and _get(row, "funding_period_minutes") == 480
        and _get(row, "funding_rate_kind") == "current_period"
    )


def funding_metrics(rows: Sequence) -> dict:
    perps = [row for row in rows if not _get(row, "expiry")]
    values = [float(_get(row, "funding_rate")) for row in perps if comparable_funding(row)]
    return {
        "funding_contract_version": FUNDING_VERSION,
        "funding_comparison": {
            "period_minutes": 480,
            "rate_kind": "current_period",
            "input_contracts": len(perps),
            "included_contracts": len(values),
            "status": "unavailable"
            if not values
            else "complete"
            if len(values) == len(perps)
            else "partial",
        },
        "average_funding_rate": sum(values) / len(values) if values else None,
        "funding_median": median(values) if values else None,
        "funding_dispersion": pstdev(values) if len(values) >= 2 else 0.0 if values else None,
    }


def funding_signal(metrics: dict) -> str:
    value = metrics.get("funding_median")
    if value is None:
        return "data_insufficient"
    return "positive_hot" if value >= 0.0003 else "negative_hot" if value <= -0.0003 else "neutral"
