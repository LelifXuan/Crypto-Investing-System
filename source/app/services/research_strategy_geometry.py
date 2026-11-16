"""Pure price geometry; no source clocks, published identity or order authority.

The live facade supplies actual registered clocks separately. Diagnostic callers
may use an explicitly unrounded reference grid, never a fictional historical tick.
"""

from dataclasses import dataclass
from decimal import Decimal, localcontext

ARITHMETIC_PRECISION = 416


def price_step(value: Decimal, step: Decimal | None, *, upward: bool) -> Decimal:
    if step is None:
        return value
    # Integer ratios prevent near-integer division rounding across a tick.
    numerator, denominator = value.as_integer_ratio()
    step_numerator, step_denominator = step.as_integer_ratio()
    top, bottom = numerator * step_denominator, denominator * step_numerator
    count = -(-top // bottom) if upward else top // bottom
    with localcontext() as context:
        context.prec = ARITHMETIC_PRECISION
        return count * step


@dataclass(frozen=True)
class PriceGeometry:
    entry_low: Decimal
    entry_high: Decimal
    trigger_price: Decimal | None
    worst_entry: Decimal
    stop_price: Decimal
    first_target: Decimal
    final_target: Decimal


def price_geometry(lower, upper, atr, parameters, *, direction, tick) -> PriceGeometry:
    """Targets use the worst allowed entry, with optional explicit grid rounding."""
    if direction not in {"long", "short"}:
        raise ValueError("strategy_direction_required")
    with localcontext() as context:
        context.prec = ARITHMETIC_PRECISION
        long = direction == "long"
        stop_buffer = parameters.stop_atr * atr
        if parameters.family == "left_trial":
            zone = parameters.zone_fraction * (upper - lower)
            raw_low, raw_high = (lower, lower + zone) if long else (upper - zone, upper)
            entry_low = price_step(raw_low, tick, upward=True)
            entry_high = price_step(raw_high, tick, upward=False)
            trigger = None
            raw_stop = lower - stop_buffer if long else upper + stop_buffer
        else:
            trigger = price_step(
                upper + parameters.buffer_atr * atr
                if long
                else lower - parameters.buffer_atr * atr,
                tick,
                upward=long,
            )
            chase = parameters.max_chase_atr * atr
            if long:
                entry_low, entry_high = trigger, price_step(trigger + chase, tick, upward=False)
            else:
                entry_low, entry_high = price_step(trigger - chase, tick, upward=True), trigger
            raw_stop = upper - stop_buffer if long else lower + stop_buffer
        stop = price_step(raw_stop, tick, upward=not long)
        worst = entry_high if long else entry_low
        gap = worst - stop if long else stop - worst
        sign = Decimal(1 if long else -1)
        first = price_step(worst + sign * parameters.first_target_r * gap, tick, upward=long)
        final = price_step(worst + sign * parameters.final_target_r * gap, tick, upward=long)
        return PriceGeometry(entry_low, entry_high, trigger, worst, stop, first, final)
