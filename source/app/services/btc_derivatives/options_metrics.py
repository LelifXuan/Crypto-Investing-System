from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from math import erf, isfinite, log, sqrt
from typing import Any, Iterable, Sequence

from app.services.btc_derivatives.max_pain import max_pain as max_pain
from app.services.btc_derivatives.models import OptionChainRow, OptionQuote
from app.services.btc_derivatives.option_aggregates import option_aggregates
from app.services.btc_derivatives.option_money import amount, midpoint, price
from app.services.btc_derivatives.option_price_contract import OPTION_PRICE_VERSION
from app.services.btc_derivatives.protection_contract import compute_protection_costs
from app.services.btc_derivatives.skew_contract import compute_skew


def safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def mid_price(bid: Any, ask: Any, mark: Any = None) -> Decimal | None:
    return midpoint(bid, ask, mark)


def spread_pct(bid: Any, ask: Any) -> float | None:
    bid_value = amount(bid)
    ask_value = amount(ask)
    if (
        bid_value is None
        or ask_value is None
        or bid_value < 0
        or ask_value <= 0
        or ask_value < bid_value
    ):
        return None
    midpoint = (bid_value + ask_value) / 2
    return float((ask_value - bid_value) / midpoint) if midpoint > 0 else None


def liquidity_class(quote: OptionQuote) -> str:
    spread = spread_pct(quote.bid, quote.ask)
    open_interest = safe_float(quote.open_interest) or 0
    volume = safe_float(quote.volume_24h) or 0
    if spread is None:
        return "poor"
    if spread <= 0.05 and (open_interest > 0 or volume > 0):
        return "good"
    if spread <= 0.10 and open_interest > 0:
        return "usable"
    return "poor"


def group_options_by_expiry(quotes: Iterable[OptionQuote]) -> dict[str, list[OptionQuote]]:
    grouped: dict[str, list[OptionQuote]] = {}
    for quote in quotes:
        grouped.setdefault(quote.expiry, []).append(quote)
    return grouped


def chain_rows_for_expiry(
    quotes: Sequence[OptionQuote],
    expiry: str,
) -> list[OptionChainRow]:
    grouped: dict[Decimal, dict[str, OptionQuote]] = {}
    for quote in quotes:
        if quote.expiry == expiry and price(quote.strike) is not None:
            grouped.setdefault(price(quote.strike), {})[quote.option_type] = quote
    return [
        OptionChainRow(
            expiry=expiry,
            strike=strike,
            call=sides.get("call"),
            put=sides.get("put"),
        )
        for strike, sides in sorted(grouped.items())
    ]


def option_walls(rows: Sequence[OptionChainRow]) -> dict[str, Any]:
    return option_aggregates(rows)["walls"]


def nearest_strike_row(
    rows: Sequence[OptionChainRow],
    spot_price: float,
) -> OptionChainRow | None:
    reference = price(spot_price)
    return (
        min(rows, key=lambda row: abs(row.strike - reference))
        if rows and reference is not None
        else None
    )


def atm_iv_for_expiry(
    rows: Sequence[OptionChainRow],
    spot_price: float,
) -> dict[str, Any]:
    row = nearest_strike_row(rows, spot_price)
    if row is None:
        return {"strike": None, "atm_iv": None, "status": "data_insufficient"}
    values = [
        value
        for value in (
            safe_float(row.call.iv) if row.call else None,
            safe_float(row.put.iv) if row.put else None,
        )
        if value is not None
    ]
    return {
        "strike": row.strike,
        "atm_iv": sum(values) / len(values) if values else None,
        "status": "ok" if values else "data_insufficient",
    }


def atm_iv_term_structure(
    quotes: Sequence[OptionQuote],
    spot_price: float,
) -> list[dict[str, Any]]:
    return [
        {
            "expiry": expiry,
            **atm_iv_for_expiry(chain_rows_for_expiry(quotes, expiry), spot_price),
        }
        for expiry in sorted(group_options_by_expiry(quotes))
    ]


def iv_smile(rows: Sequence[OptionChainRow]) -> list[dict[str, Any]]:
    return [
        {
            "strike": row.strike,
            "call_iv": safe_float(row.call.iv) if row.call else None,
            "put_iv": safe_float(row.put.iv) if row.put else None,
        }
        for row in rows
    ]


def _normal_cdf(value: float) -> float:
    return 0.5 * (1 + erf(value / sqrt(2)))


def model_delta(
    quote: OptionQuote,
    *,
    spot_price: float | None,
    as_of: date | None,
) -> float | None:
    expiry = None
    try:
        expiry = datetime.strptime(quote.expiry, "%Y-%m-%d").date()
    except ValueError:
        return None
    modern = quote.price_contract_version == OPTION_PRICE_VERSION
    spot = safe_float(quote.model_reference_price if modern else spot_price)
    strike = safe_float(quote.strike)
    volatility = safe_float(quote.iv)
    if (
        spot is None
        or spot <= 0
        or strike is None
        or strike <= 0
        or volatility is None
        or volatility <= 0
        or as_of is None
    ):
        return None
    if modern:
        if (
            quote.expires_at is None
            or quote.observed_at is None
            or quote.expires_at.tzinfo is None
            or quote.observed_at.tzinfo is None
        ):
            return None
        years = (quote.expires_at - quote.observed_at).total_seconds() / (365 * 86400)
    else:
        years = (expiry - as_of).days / 365
    if years <= 0:
        return None
    scale = volatility * sqrt(years)
    if not isfinite(scale) or scale <= 0:
        return None
    d1 = (log(spot) - log(strike)) / scale + 0.5 * scale
    if not isfinite(d1):
        return None
    call_delta = _normal_cdf(d1)
    return call_delta if quote.option_type == "call" else call_delta - 1


def skew_25d(
    quotes: Sequence[OptionQuote],
    spot_price: float | None = None,
    *,
    as_of: date | None = None,
    fallback_quotes: Sequence[OptionQuote] = (),
    delta_tolerance: float = 0.15,
) -> dict[str, Any]:
    # Retain the old keyword for callers, but never use another expiry to fill
    # a missing leg. Term consensus is computed from complete individual terms.
    return compute_skew(
        quotes, spot_price, as_of=as_of, delta_tolerance=delta_tolerance, model=model_delta
    )


def standardized_protection_costs(
    quotes: Sequence[OptionQuote],
    *,
    spot_price: float,
    as_of: date,
) -> dict[str, Any]:
    return compute_protection_costs(
        quotes, spot_price, as_of=as_of, model=model_delta, liquidity=liquidity_class
    )


def put_call_ratios(rows: Sequence[OptionChainRow]) -> dict[str, Any]:
    return option_aggregates(rows)["ratios"]
