"""Wilder directional movement: actual pairs and defined DX, never zero padding."""

from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Sequence

DMI_FORMULA_VERSION = "wilder-dmi-pairs-v2"
DMI_WORKING_PRECISION = 416


def directional_series(
    highs: Sequence[Decimal], lows: Sequence[Decimal], closes: Sequence[Decimal], period: int = 14
):
    """Return aligned exact-decimal arrays, with None for undefined values.

    The first candle has no preceding DM/TR pair. DI starts after `period`
    actual pairs; ADX starts after `period` defined DX values. With period=14
    these are indices 14 and 27. Zero TR resets ADX initialization; nonzero TR
    and both DM zero has DX=0. This is the explicit mean seed used by the v17
    research input, not a claim of identical seeds to every TA library.
    """
    if type(period) is not int or period < 1:
        raise ValueError("dmi_period_invalid")
    if not len(highs) == len(lows) == len(closes):
        raise ValueError("dmi_length_mismatch")
    if any(not v.is_finite() for seq in (highs, lows, closes) for v in seq):
        raise ValueError("dmi_nonfinite_input")
    result = {name: [None] * len(closes) for name in ("plus_di", "minus_di", "dx", "adx")}
    tr_sum = plus_sum = minus_sum = Decimal(0)
    dx_seed = []
    adx = None

    def output(value):
        with localcontext() as context:
            context.prec, context.rounding = 64, ROUND_HALF_EVEN
            return +value

    with localcontext() as context:
        context.prec, context.rounding = DMI_WORKING_PRECISION, ROUND_HALF_EVEN
        for index in range(1, len(closes)):
            up, down = highs[index] - highs[index - 1], lows[index - 1] - lows[index]
            plus = up if up > 0 and up > down else Decimal(0)
            minus = down if down > 0 and down > up else Decimal(0)
            tr = max(
                highs[index] - lows[index],
                abs(highs[index] - closes[index - 1]),
                abs(lows[index] - closes[index - 1]),
            )
            if index <= period:
                tr_sum += tr
                plus_sum += plus
                minus_sum += minus
            else:
                tr_sum = tr_sum - tr_sum / period + tr
                plus_sum = plus_sum - plus_sum / period + plus
                minus_sum = minus_sum - minus_sum / period + minus
            if index < period:
                continue
            if tr_sum == 0:
                adx, dx_seed = None, []
                continue
            result["plus_di"][index] = output(100 * plus_sum / tr_sum)
            result["minus_di"][index] = output(100 * minus_sum / tr_sum)
            dx = (
                100 * abs(plus_sum - minus_sum) / (plus_sum + minus_sum)
                if plus_sum + minus_sum
                else Decimal(0)
            )
            result["dx"][index] = output(dx)
            if adx is None:
                dx_seed.append(dx)
                if len(dx_seed) == period:
                    adx = sum(dx_seed, Decimal(0)) / period
            else:
                adx = (adx * (period - 1) + dx) / period
            if adx is not None:
                result["adx"][index] = output(adx)
    return result
