"""Exact OI amounts and product units; ratios belong in the display metrics."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

FUTURES_OI_VERSION = "futures-oi.v2"
DERIBIT_OI_DOCUMENTATION = (
    "https://docs.deribit.com/api-reference/market-data/public-get_book_summary_by_currency"
)
_BTC_PRODUCT = re.compile(r"BTC(?:_(USDC|USDT))?-(PERPETUAL|\d{1,2}[A-Z]{3}\d{2})\Z")


def amount(value: Any) -> Decimal | None:
    """Preserve missing/invalid, including bool, NaN, infinity and negatives."""
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return parsed if parsed.is_finite() and parsed >= 0 else None


def price(value: Any) -> Decimal | None:
    """Zero can be real OI, but cannot value a BTC futures position."""
    parsed = amount(value)
    return parsed if parsed is not None and parsed > 0 else None


def product(*values: Any) -> Decimal | None:
    parsed = [amount(value) for value in values]
    if any(value is None for value in parsed):
        return None
    # Do not inherit a caller's small accounting precision for market amounts.
    with localcontext() as context:
        context.prec = max(50, sum(len(value.as_tuple().digits) for value in parsed) + 8)
        result = Decimal(1)
        for value in parsed:
            result *= value
        return result


def total(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    with localcontext() as context:
        context.prec = max(
            50,
            max(value.adjusted() for value in values)
            - min(value.as_tuple().exponent for value in values)
            + len(str(len(values)))
            + 4,
        )
        return sum(values, Decimal(0))


def deribit_product(instrument: str, base: str | None, quote: str | None):
    """Recognize actual dates and an internally consistent BTC quotation."""
    if (base is not None and not isinstance(base, str)) or (
        quote is not None and not isinstance(quote, str)
    ):
        return None
    match = _BTC_PRODUCT.fullmatch(instrument) if isinstance(instrument, str) else None
    if not match:
        return None
    linear_quote, suffix = match.groups()
    if linear_quote:
        # The documented linear-futures BTC unit does not establish the native
        # unit of a linear perpetual. Do not guess that additional contract.
        if base != "BTC" or quote != linear_quote or suffix == "PERPETUAL":
            return None
    elif base not in {None, "", "BTC"} or quote not in {None, "", "USD"}:
        return None
    try:
        expiry = (
            None
            if suffix == "PERPETUAL"
            else datetime.strptime(suffix, "%d%b%y").date().isoformat()
        )
    except ValueError:
        return None
    return linear_quote or "USD", "BTC" if linear_quote else "USD", expiry


def deribit_oi_unit(instrument: str, base: str | None, quote: str | None) -> str | None:
    """Book-summary OI is USD for inverse BTC products, BTC for linear futures.

    Accept the documented inverse product names when old book responses omit
    currencies; never assume a multiplier for an unrecognised contract.
    """
    spec = deribit_product(instrument, base, quote)
    return spec[1] if spec else None
