"""Exact inputs for macro comparisons; independent of the active Decimal context."""

import hashlib
import json
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction


def macro_decimal(value):
    with localcontext() as context:
        context.prec = 64
        context.rounding = ROUND_HALF_EVEN
        return Decimal(value.numerator) / Decimal(value.denominator)


def price_returns(before, after):
    difference = Fraction(after) - Fraction(before)
    return macro_decimal(difference), macro_decimal(difference / Fraction(before) * 100)


def reaction_sample_hash(series, before_ms, before_price, after_ms, after_price):
    # Only inputs to the return enter this identity. An OHLC/volume revision is
    # still preserved by the complete price archive hash, but cannot manufacture
    # a revised macro price reaction when both closing prices are unchanged.
    sample = {
        "formula": "macro-closed-bar-reaction-v1",
        "series": series.key,
        "before": [before_ms, str(Fraction(before_price))],
        "after": [after_ms, str(Fraction(after_price))],
    }
    return hashlib.sha256(
        json.dumps(sample, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
