"""Wire funding periods to the native rate from the same product and window."""

from __future__ import annotations

from datetime import datetime, timedelta

from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.funding_contract import (
    epoch_clock,
    interval_minutes,
    native_rate,
    verified_funding,
)


def _assign(row: NormalizedPerpSnapshot, fields: dict, source: str, clock=None):
    for field, value in fields.items():
        setattr(row, field, value)
        if value is not None:
            row.field_sources[field] = source
            if clock is not None:
                row.field_timestamps[field] = clock


def attach_binance_funding(row: NormalizedPerpSnapshot, premium: dict, info, received_at) -> None:
    """An omitted symbol is not proof of a current eight-hour interval.

    premiumIndex supplies the latest rate and next settlement; fundingInfo
    supplies only explicitly adjusted intervals and has no native clock.
    Match that metadata by symbol and its ORIGINAL receipt, never by history.
    """
    clock = epoch_clock(premium.get("time"))
    settlement = epoch_clock(premium.get("nextFundingTime"))
    matches = (
        [item for item in info if isinstance(item, dict) and item.get("symbol") == "BTCUSDT"]
        if isinstance(info, list)
        else []
    )
    # This endpoint declares integer hours, unlike other providers which can
    # express sub-hour periods. Never accept a fractional Binance hour here.
    periods = [interval_minutes(item.get("fundingIntervalHours")) for item in matches]
    periods = [p if p is not None and p % 60 == 0 else None for p in periods]
    period = (
        periods[0] if periods and all(p is not None and p == periods[0] for p in periods) else None
    )
    coherent = (
        row.provider == "binance_futures"
        and row.instrument == premium.get("symbol") == "BTCUSDT"
        and native_rate(premium.get("lastFundingRate")) is not None
        and clock is not None
        and isinstance(received_at, datetime)
        and received_at.tzinfo is not None
        and abs(clock - received_at) <= timedelta(seconds=60)
        and period is not None
        and settlement is not None
        and -timedelta(seconds=30) <= settlement - clock <= timedelta(minutes=period, seconds=30)
    )
    if (
        not clock
        or not settlement
        or not -timedelta(seconds=30) <= settlement - clock <= timedelta(days=1, seconds=30)
    ):
        settlement = None
    _assign(
        row,
        verified_funding(
            period if coherent else None, "current_period" if coherent else "unknown", settlement
        ),
        "premium_index.lastFundingRate/nextFundingTime",
        clock,
    )
    if row.funding_rate is not None and clock:
        row.field_sources["funding_rate"] = "premium_index.lastFundingRate"
        row.field_timestamps["funding_rate"] = clock
    if coherent:
        row.field_sources["funding_period_minutes"] = (
            "funding_info.fundingIntervalHours (original receipt UTC)"
        )
        row.field_timestamps["funding_period_minutes"] = received_at


def attach_okx_funding(row: NormalizedPerpSnapshot, wire: dict, source: str) -> None:
    at, after = epoch_clock(wire.get("fundingTime")), epoch_clock(wire.get("nextFundingTime"))
    clock = epoch_clock(wire.get("ts"))
    period = None
    if at and after:
        minutes = (after - at) // timedelta(minutes=1)
        if 0 < minutes <= 1440 and after - at == timedelta(minutes=minutes):
            period = minutes
    kind = wire.get("method")
    if not isinstance(kind, str) or kind not in {"current_period", "next_period"}:
        kind = "unknown"
    if (
        at
        and clock
        and (
            at < clock - timedelta(seconds=30)
            or period
            and at - clock > timedelta(minutes=period, seconds=30)
        )
    ):
        period, kind = None, "unknown"
    _assign(row, verified_funding(period, kind, at), source, clock)


def attach_bitget_funding(
    row: NormalizedPerpSnapshot, ticker: dict, funding: dict, response_clock
) -> None:
    ticker_clock = epoch_clock(ticker.get("ts"))
    period = interval_minutes(funding.get("fundingRateInterval"))
    settlement = epoch_clock(funding.get("nextUpdate"))
    same_packet = row.field_sources.get("funding_rate") == "funding.fundingRate"
    coherent = same_packet or (
        ticker_clock is not None
        and response_clock is not None
        and abs(ticker_clock - response_clock) <= timedelta(seconds=60)
    )
    if native_rate(funding.get("fundingRate")) is None:
        coherent = False
    clock = response_clock if same_packet else ticker_clock
    if (
        settlement
        and clock
        and (
            settlement < clock - timedelta(seconds=30)
            or period
            and settlement - clock > timedelta(minutes=period, seconds=30)
        )
    ):
        coherent = False
    if not coherent:
        period, settlement = None, None
    _assign(
        row,
        verified_funding(period, "current_period", settlement),
        "funding.fundingRateInterval/nextUpdate",
        response_clock if coherent else None,
    )
    if same_packet and response_clock is not None:
        row.field_timestamps["funding_rate"] = response_clock


def bybit_funding_fields(ticker: dict) -> dict:
    return verified_funding(
        interval_minutes(ticker.get("fundingIntervalHour")),
        "current_period",
        epoch_clock(ticker.get("nextFundingTime")),
    )
