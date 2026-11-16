"""Validate a current quote basket for temporary ETF valuation only."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

CHINA_TIME = timezone(timedelta(hours=8))
UTC = timezone.utc


@dataclass(frozen=True, slots=True)
class LiveEtfValuation:
    day: date
    prices: dict[str, Decimal]
    observed_at: datetime
    sources: tuple[str, ...]

    def fingerprint(self) -> str:
        material = {
            "day": self.day.isoformat(),
            "prices": {code: str(price) for code, price in sorted(self.prices.items())},
            "observed_at": self.observed_at.isoformat(),
            "sources": self.sources,
        }
        return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


def valuation_session(now: datetime) -> bool:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(CHINA_TIME)
    return local.weekday() < 5 and time(9, 30) <= local.time().replace(tzinfo=None) < time(15, 10)


def validated_live_valuation(
    payload: dict[str, Any] | None, required_codes: set[str], now: datetime
) -> LiveEtfValuation | None:
    """Return a complete same-day basket; reject stale, partial and future ticks."""
    if not payload or not required_codes or not valuation_session(now):
        return None
    if payload.get("source_status") not in {"ok", "partial"}:
        return None
    if payload.get("cache_status") in {"stale", "history_fallback", "empty"}:
        return None
    local_now = now.astimezone(CHINA_TIME)
    # The exchange has a lunch break: a valid 11:30 quote stays the latest
    # observation until the afternoon session starts.
    freshness_clock = local_now
    if time(11, 30) <= local_now.time().replace(tzinfo=None) < time(13, 0):
        freshness_clock = local_now.replace(hour=11, minute=30, second=0, microsecond=0)
    prices: dict[str, Decimal] = {}
    clocks: list[datetime] = []
    sources: set[str] = set()
    for group in payload.get("groups", []):
        for item in group.get("items", []):
            code = str(item.get("code") or "")
            if code not in required_codes or item.get("status") != "ok":
                continue
            try:
                price = Decimal(str(item.get("last_price")))
                raw_time = item.get("quote_time")
                observed = (
                    raw_time if isinstance(raw_time, datetime) else datetime.fromisoformat(raw_time)
                )
            except (InvalidOperation, ValueError, TypeError):
                return None
            if not price.is_finite() or price <= 0 or observed.tzinfo is None:
                return None
            local_quote = observed.astimezone(CHINA_TIME)
            if local_quote.date() != local_now.date() or local_quote > local_now + timedelta(
                seconds=30
            ):
                return None
            if freshness_clock - local_quote > timedelta(minutes=10):
                return None
            source = str(item.get("source") or "")
            if not source or source == "daily_history_fallback":
                return None
            prices[code] = price
            clocks.append(observed.astimezone(UTC))
            sources.add(source)
    if set(prices) != required_codes:
        return None
    return LiveEtfValuation(local_now.date(), prices, min(clocks), tuple(sorted(sources)))
