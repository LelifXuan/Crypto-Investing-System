"""Fixed-horizon expansion and persistence, unrelated to trade holding segments."""

from decimal import localcontext

from app.schemas.research_diagnostic import DiagnosticPriceOutcome


def observe_price_outcome(bars, formation, decision_close, *, stamp, duration, count):
    observed = [bars.get(stamp + i * duration) for i in range(count)]
    actual = sum(value is not None for value in observed)
    if actual != count:
        return DiagnosticPriceOutcome(
            expected_bars=count, actual_bars=actual, status="coverage_gap"
        )
    upper = lower = upper_run = lower_run = 0
    for row in observed:
        upper_run = upper_run + 1 if row.close > formation.upper else 0
        lower_run = lower_run + 1 if row.close < formation.lower else 0
        upper, lower = max(upper, upper_run), max(lower, lower_run)
    with localcontext() as context:
        context.prec = 416
        return DiagnosticPriceOutcome(
            expected_bars=count,
            actual_bars=actual,
            status="complete",
            high_low_range_over_frozen_atr=(
                max(row.high for row in observed) - min(row.low for row in observed)
            )
            / formation.atr,
            maximum_absolute_close_change_over_frozen_atr=max(
                abs(row.close - decision_close) for row in observed
            )
            / formation.atr,
            longest_upper_close_run=upper,
            longest_lower_close_run=lower,
            terminal_close_location="above"
            if observed[-1].close > formation.upper
            else "below"
            if observed[-1].close < formation.lower
            else "inside",
        )
