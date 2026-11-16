"""Availability gates shared by macro producers and research consumers."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Any

UNAVAILABLE = {"missing", "unavailable", "source_unavailable", "error", "unknown"}


def finite_score(value: Any) -> float | None:
    """Dimensionless score conversion; zero is a valid observation, not absence."""
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        number = Decimal(str(value))
        converted = float(number)
        return converted if number.is_finite() and isfinite(converted) else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def macro_judgement_available(payload: Mapping[str, Any] | None) -> bool:
    if not payload:
        return False
    if str(payload.get("status") or "").lower() in UNAVAILABLE:
        return False
    if str(payload.get("confidence") or "").lower() == "unavailable":
        return False
    completeness = payload.get("data_completeness")
    if isinstance(completeness, Mapping) and "effective_count" in completeness:
        count = finite_score(completeness.get("effective_count"))
        if count is None or count <= 0:
            return False
    if str(payload.get("regime_key") or "").lower() in UNAVAILABLE:
        return False
    for key in ("total_score", "score"):
        if finite_score(payload.get(key)) is not None:
            return True
    # Older published contexts can carry a qualitative regime without a numeric
    # score. Preserve the regime, but never synthesize its missing strength.
    return str(payload.get("regime_key") or "").lower() in {"risk_on", "risk_off", "neutral"}
