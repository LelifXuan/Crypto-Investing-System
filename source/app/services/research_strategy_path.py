"""Pure OHLC path arithmetic shared by published plans and diagnostics.

No publication identity, knowledge clock, account access, persistence or order
permission enters this module. Facades validate their own provenance and types.
The mode flags preserve the legacy separate-cost and current full-fill models.
"""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any

from app.services.research_strategy_geometry import ARITHMETIC_PRECISION
from app.services.research_strategy_geometry import price_step as _step


@dataclass(frozen=True)
class PathInstrument:
    tick_size: Decimal | None
    lot_size: Decimal
    base_units_per_quantity: Decimal
    minimum_quantity: Decimal
    minimum_notional: Decimal
    maximum_market_notional: Decimal | None
    valid_from_ms: int
    valid_until_ms: int


@dataclass(frozen=True)
class PathTrace:
    state: str
    reason: str | None
    attempts: int = 0
    evaluated_bars: int = 0
    last_evaluated_open_ms: int | None = None
    remaining_quantity: Decimal = Decimal(0)
    events: tuple[dict[str, Any], ...] = ()
    gross: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)
    holding: Decimal = Decimal(0)
    slippage: Decimal = Decimal(0)
    aggregate_cost: Decimal = Decimal(0)
    entry_notional_total: Decimal = Decimal(0)
    net: Decimal | None = None


def replay_price_path(
    levels,
    parameters,
    instrument,
    scenario,
    rows,
    *,
    duration,
    as_of_ms,
    entry_end_ms=None,
    bundled=True,
    liquid=True,
):
    with localcontext() as context:
        context.prec = ARITHMETIC_PRECISION
        return _replay(
            levels,
            parameters,
            instrument,
            scenario,
            rows,
            duration=duration,
            as_of_ms=as_of_ms,
            entry_end_ms=entry_end_ms,
            bundled=bundled,
            liquid=liquid,
        )


def _replay(
    levels,
    parameters,
    instrument,
    scenario,
    rows,
    *,
    duration,
    as_of_ms,
    entry_end_ms,
    bundled,
    liquid,
):
    events = []
    state, reason, attempts, evaluated = "waiting", None, 0, 0
    last_evaluated_open_ms = None
    remaining, entry_fill, entry_reference, entry_open = Decimal(0), None, None, None
    stop, first_seen, partial_done, streak = levels.stop_price, False, False, 0
    gross = fees = holding = slippage = aggregate_cost = Decimal(0)
    pending_reference = None
    entry_notional_total = Decimal(0)
    eligible_open = levels.activation_open_ms
    costs = scenario.costs
    long = levels.direction == "long"
    sign = Decimal(1 if long else -1)

    def event(kind, bar, *, at_open=False, reference=None, fill=None, quantity=None, why=None):
        events.append(
            dict(
                kind=kind,
                attempt=attempts,
                bar_open_ms=bar.ts_open,
                observed_at_ms=bar.ts_open if at_open else bar.ts_open + duration,
                reference_price=reference,
                model_fill_price=fill,
                quantity=quantity,
                reason=why,
            )
        )

    def finish():
        net = (
            gross - fees - holding - aggregate_cost
            if state in {"completed", "expired", "cancelled", "invalidated", "version_ended"}
            and remaining == 0
            else None
        )
        return PathTrace(
            state=state,
            reason=reason,
            attempts=attempts,
            evaluated_bars=evaluated,
            last_evaluated_open_ms=last_evaluated_open_ms,
            remaining_quantity=remaining,
            events=tuple(events),
            gross=gross,
            fees=fees,
            holding=holding,
            slippage=slippage,
            aggregate_cost=aggregate_cost,
            entry_notional_total=entry_notional_total,
            net=net,
        )

    bars = {bar.ts_open: bar for bar in rows if bar.closed}
    end = min(
        (as_of_ms // duration) * duration,
        levels.expires_close_ms + (parameters.holding_bars + 1) * duration,
    )
    if max(0, (end - eligible_open) // duration) > 5000:
        state, reason = "blocked", "simulation_bar_budget_exceeded"
        return finish()

    def exit_quantity(bar, quantity, reference, kind, *, at_open=False):
        nonlocal remaining, gross, fees, holding, slippage, state, reason
        if not liquid and (
            quantity < instrument.minimum_quantity
            or (
                quantity * instrument.base_units_per_quantity * reference
                < instrument.minimum_notional
            )
        ):
            state, reason = "ambiguous", "exit_minimum_order_exception_not_verified"
            event("unexecutable_exit", bar, at_open=at_open, reference=reference, why=reason)
            return False
        if (
            not liquid
            and instrument.maximum_market_notional is not None
            and (
                quantity * instrument.base_units_per_quantity * reference
                > instrument.maximum_market_notional
            )
        ):
            state, reason = "ambiguous", "exit_notional_exceeds_single_market_order_limit"
            event("unexecutable_exit", bar, at_open=at_open, reference=reference, why=reason)
            return False
        fill = reference * (1 - sign * costs.stop_slippage_rate)
        base = quantity * instrument.base_units_per_quantity
        gross += sign * (fill - entry_fill) * base
        fees += fill * base * costs.exit_fee_rate
        holding += entry_reference * base * costs.holding_cost_rate_reserve
        slippage += abs(reference - fill) * base
        remaining -= quantity
        event(kind, bar, at_open=at_open, reference=reference, fill=fill, quantity=quantity)
        return True

    def partial(bar, reference, *, at_open=False):
        nonlocal first_seen, partial_done
        first_seen = True
        quantity = (
            scenario.quantity * parameters.first_exit_fraction
            if liquid
            else _step(
                scenario.quantity * parameters.first_exit_fraction,
                instrument.lot_size,
                upward=False,
            )
        )
        notional = quantity * instrument.base_units_per_quantity * reference
        tail = remaining - quantity
        if not liquid and (
            quantity < instrument.minimum_quantity
            or notional < instrument.minimum_notional
            or tail < instrument.minimum_quantity
            or tail * instrument.base_units_per_quantity * reference < instrument.minimum_notional
        ):
            event("small_partial_retained", bar, at_open=at_open, why="below_minimum_order")
        else:
            partial_done = exit_quantity(
                bar, quantity, reference, "partial_target", at_open=at_open
            )

    for stamp in range(eligible_open, end, duration):
        if remaining == 0 and entry_end_ms is not None and entry_end_ms <= levels.expires_close_ms:
            if stamp >= entry_end_ms or (
                state != "pending_entry" and stamp + duration >= entry_end_ms
            ):
                state, reason = "version_ended", "strategy_revision_superseded"
                break
        if remaining == 0 and stamp >= levels.expires_close_ms:
            state = "completed" if attempts else "expired"
            break
        bar = bars.get(stamp)
        if bar is None:
            state, reason = "insufficient_coverage", "missing_complete_bar"
            # Record the expected interval without inventing an OHLC candle.
            events.append(
                dict(
                    kind="coverage_gap",
                    attempt=attempts,
                    bar_open_ms=stamp,
                    observed_at_ms=stamp + duration,
                    reason=reason,
                )
            )
            break
        evaluated += 1
        last_evaluated_open_ms = stamp
        if remaining == 0 and stamp < eligible_open:
            state = "cooldown"
            continue
        if state == "pending_entry":
            if not (instrument.valid_from_ms <= stamp < instrument.valid_until_ms):
                state, reason = "cancelled", "instrument_metadata_expired_at_entry"
                event("entry_cancelled", bar, at_open=True, why=reason)
                break
            reference = pending_reference if liquid else bar.open
            if reference is None or not levels.entry_low <= reference <= levels.entry_high:
                state, reason = (
                    "cancelled",
                    (
                        "signal_close_outside_entry_or_chase_zone"
                        if liquid
                        else "next_open_outside_entry_or_chase_zone"
                    ),
                )
                event("entry_cancelled", bar, at_open=True, reference=reference, why=reason)
                break
            notional = reference * scenario.quantity * instrument.base_units_per_quantity
            if (
                not liquid
                and instrument.maximum_market_notional is not None
                and (
                    notional * max(Decimal(1), Decimal(1) + sign * costs.entry_slippage_rate)
                    > instrument.maximum_market_notional
                )
            ):
                state, reason = "cancelled", "entry_notional_exceeds_market_order_limit"
                event("entry_cancelled", bar, at_open=True, why=reason)
                break
            if not liquid and notional < instrument.minimum_notional:
                state, reason = "cancelled", "entry_below_minimum_notional"
                event("entry_cancelled", bar, at_open=True, why=reason)
                break
            attempts += 1
            remaining, entry_reference, entry_open = scenario.quantity, reference, stamp
            entry_fill = reference * (1 + sign * costs.entry_slippage_rate)
            base = remaining * instrument.base_units_per_quantity
            entry_notional_total += reference * base
            if bundled:
                # Reserve the full round-trip assumption on every new entry,
                # regardless of partial exits; never charge it again on exit.
                aggregate_cost += reference * base * costs.round_trip_rate
            fees += entry_fill * base * costs.entry_fee_rate
            slippage += abs(entry_fill - reference) * base
            stop, first_seen, partial_done, state = levels.stop_price, False, False, "open"
            event(
                "entry", bar, at_open=True, reference=reference, fill=entry_fill, quantity=remaining
            )
        if remaining > 0:
            if stamp + duration > instrument.valid_until_ms:
                state, reason = "ambiguous", "instrument_metadata_expires_during_position"
                event("unexecutable_exit", bar, why=reason)
                break
            open_stop = not liquid and (bar.open <= stop if long else bar.open >= stop)
            open_final = not liquid and (
                bar.open >= levels.final_target if long else bar.open <= levels.final_target
            )
            open_first = not liquid and (
                bar.open >= levels.first_target if long else bar.open <= levels.first_target
            )
            if open_stop:
                exit_quantity(bar, remaining, bar.open, "protective_stop", at_open=True)
            elif stamp >= entry_open + parameters.holding_bars * duration:
                reference = bars[stamp - duration].close if liquid else bar.open
                exit_quantity(bar, remaining, reference, "time_exit", at_open=True)
            elif open_final:
                exit_quantity(bar, remaining, bar.open, "final_target", at_open=True)
            else:
                if open_first and not first_seen:
                    partial(bar, bar.open, at_open=True)
                stop_hit = bar.low <= stop if long else bar.high >= stop
                final_hit = (
                    bar.high >= levels.final_target if long else bar.low <= levels.final_target
                )
                first_hit = not first_seen and (
                    bar.high >= levels.first_target if long else bar.low <= levels.first_target
                )
                if stop_hit and (first_hit or final_hit):
                    state, reason = "ambiguous", "intrabar_stop_and_target_order_unknown"
                    event("ambiguous_exit", bar, why=reason)
                    break
                if stop_hit:
                    exit_quantity(bar, remaining, stop, "protective_stop")
                else:
                    if first_hit:
                        partial(bar, levels.first_target)
                    if final_hit:
                        exit_quantity(bar, remaining, levels.final_target, "final_target")
            if state == "ambiguous":
                break
            if remaining == 0:
                if attempts >= parameters.max_attempts:
                    state = "completed"
                    break
                # Do not reuse a signal from the exit bar, even for open exits.
                eligible_open = stamp + (parameters.cooldown_bars + 1) * duration
                state, streak = "cooldown", 0
                continue
            if partial_done:
                # Only this closed bar's close and the original ATR multiplier
                # may tighten the stop. The new level applies from the NEXT bar.
                candidate = bar.close - sign * parameters.trail_atr * levels.frozen_atr
                candidate = _step(candidate, instrument.tick_size, upward=not long)
                tighter = candidate > stop if long else candidate < stop
                if tighter and candidate > 0:
                    stop = candidate
                    event("trailing_update", bar, reference=stop)
            continue
        invalidated = bar.close <= levels.stop_price if long else bar.close >= levels.stop_price
        if invalidated:
            state, reason = "invalidated", "preentry_close_beyond_frozen_stop"
            event("preentry_invalidated", bar, reference=bar.close, why=reason)
            break
        if parameters.family == "left_trial":
            hit = levels.entry_low <= bar.close <= levels.entry_high
        else:
            hit = bar.close > levels.trigger_price if long else bar.close < levels.trigger_price
        streak = streak + 1 if hit else 0
        if streak >= parameters.confirmation_closes:
            state = "pending_entry"
            pending_reference = bar.close
            event("signal", bar, reference=bar.close)
        else:
            state = "waiting"
    else:
        if (
            remaining == 0
            and entry_end_ms is not None
            and (entry_end_ms <= levels.expires_close_ms and as_of_ms >= entry_end_ms)
        ):
            state, reason = "version_ended", "strategy_revision_superseded"
        elif remaining == 0 and end >= levels.expires_close_ms:
            state = "completed" if attempts else "expired"
    return finish()
