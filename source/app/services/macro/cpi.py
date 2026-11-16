"""CPI headline year-over-year readings from matching NSA monthly indices.

Release calendars describe announcement schedules. They cannot provide this
observation, nor can an SA month-over-month change stand in for a headline YoY.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import Iterable

from app.services.macro.providers.base import MacroFetchPoint

CONTRACT = "macro-cpi-yearly-v1"
CPI_YEARLY_SOURCES = {
    "us_cpi_yoy": (("fred", "CPIAUCNS"), ("bls", "CUUR0000SA0")),
    "us_core_cpi_yoy": (("fred", "CPILFENS"), ("bls", "CUUR0000SA0L1E")),
}


@dataclass(frozen=True)
class CpiYearlyReading:
    observation_ts: datetime
    value: Decimal
    metadata: dict


@dataclass(frozen=True)
class CpiPreparedRead:
    reading: CpiYearlyReading | None
    provider: str | None
    symbol: str | None
    attempts: tuple[dict, ...]
    checked_at: datetime


async def prepare_yearly_cpi(registry, key: str, *, now: datetime, minimum_period=None):
    """Fetch outside the writer transaction; every failed source stays explicit."""
    attempts = []
    for provider, symbol in CPI_YEARLY_SOURCES[key]:
        implementation = registry.resolve(source_provider=provider, source_kind="raw_series")
        fetch = getattr(implementation, "fetch_history", None)
        started = time.perf_counter()
        try:
            if not callable(fetch):
                raise ValueError("cpi_history_provider_unavailable")
            history = await asyncio.wait_for(fetch(symbol, lookback_points=24), timeout=25)
            reading = yearly_cpi(history, provider=provider, symbol=symbol, now=now)
            lag = (
                (now.year - reading.observation_ts.year) * 12
                + now.month
                - reading.observation_ts.month
            )
            if lag > 2:
                raise ValueError("cpi_latest_month_too_old")
            if minimum_period is not None:
                minimum = (
                    minimum_period.replace(tzinfo=UTC)
                    if minimum_period.tzinfo is None
                    else minimum_period
                )
                if reading.observation_ts < minimum:
                    raise ValueError("cpi_provider_older_than_published")
        except Exception as error:
            attempts.append(
                dict(
                    provider_key=provider,
                    source_key=symbol,
                    status="error",
                    message=str(error) or type(error).__name__,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            )
            continue
        attempts.append(
            dict(
                provider_key=provider,
                source_key=symbol,
                status="live",
                message=None,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        )
        return CpiPreparedRead(reading, provider, symbol, tuple(attempts), now)
    return CpiPreparedRead(None, None, None, tuple(attempts), now)


def yearly_cpi(
    points: Iterable[MacroFetchPoint], *, provider: str, symbol: str, now: datetime
) -> CpiYearlyReading:
    """Use the identical series' exact month one year earlier; never a nearby row.

    CPI indices are positive. Missing monthly points are allowed, but the target
    and its year-ago month must both exist. Provider revisions append a new input
    identity. Eighteen decimal places match the observation's numeric contract.
    """
    if (provider, symbol) not in {s for rows in CPI_YEARLY_SOURCES.values() for s in rows}:
        raise ValueError("cpi_nsa_series_required")
    values: dict[datetime, Decimal] = {}
    cutoff = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    for point in points:
        if point.observation_ts is None or point.value is None:
            continue
        if point.status not in {"ok", "live"}:
            continue
        stamp = point.observation_ts
        stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
        if stamp > cutoff:
            continue
        if stamp.day != 1 or any((stamp.hour, stamp.minute, stamp.second, stamp.microsecond)):
            raise ValueError("cpi_month_start_required")
        value = Decimal(str(point.value))
        if not value.is_finite() or value <= 0:
            raise ValueError("cpi_invalid_index")
        if stamp in values and values[stamp] != value:
            raise ValueError("cpi_conflicting_month")
        values[stamp] = value
    if not values:
        raise ValueError("cpi_no_valid_history")
    latest = max(values)
    base = latest.replace(year=latest.year - 1)
    if base not in values:
        raise ValueError("cpi_year_ago_month_missing")
    inputs = {
        "base_month": base.isoformat(),
        "base_index": str(values[base]),
        "month": latest.isoformat(),
        "index": str(values[latest]),
        "provider": provider,
        "source_symbol": symbol,
        "seasonal_adjustment": "NSA",
        "formula_version": CONTRACT,
    }
    with localcontext() as context:
        context.prec = 50
        value = ((values[latest] / values[base] - 1) * 100).quantize(Decimal("1e-18"))
    identity = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    metadata = {
        **inputs,
        "observation_contract": CONTRACT,
        "input_hash": identity,
        "transform_applied": "yoy_pct",
        "transform_source": f"{symbol}_yoy_pct",
        "value_basis": "monthly_series_12_month_change",
        "is_release_print": False,
    }
    return CpiYearlyReading(latest, value, metadata)
