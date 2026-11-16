"""Price-excursion bounds over held segments, never full exit-bar point estimates."""

from decimal import Decimal, localcontext

from app.schemas.research_diagnostic import DiagnosticExcursion

TERMINAL = {"final_target", "protective_stop", "time_exit", "ambiguous_exit"}
UNKNOWN = {"coverage_gap", "unexecutable_exit"}


def excursion_bounds(trace, history, direction):
    with localcontext() as context:
        context.prec = 416
        return _bounds(trace, history, direction)


def _bounds(trace, history, direction):
    bars = {row.ts_open: row for row in history.candles if row.closed}
    result = []
    duration = history.series.duration_ms
    for attempt in range(1, trace.attempts + 1):
        events = [value for value in trace.events if value["attempt"] == attempt]
        entry = next(value for value in events if value["kind"] == "entry")
        stop = next((value for value in events if value["kind"] in TERMINAL | UNKNOWN), None)
        end = stop["bar_open_ms"] if stop else trace.last_evaluated_open_ms
        unavailable = None
        if stop and stop["kind"] in UNKNOWN:
            unavailable = "incomplete_held_path"
        price = entry["model_fill_price"]
        known, possible = [price], [price]
        for stamp in range(entry["bar_open_ms"], end + duration, duration):
            if unavailable:
                break
            row = bars.get(stamp)
            if row is None:
                unavailable = "missing_held_bar"
                break
            terminal = stop is not None and stamp == end
            if terminal and stop["observed_at_ms"] == stamp:
                # Planned time exits use the prior close. No high/low/open from
                # the newly opening bar belongs to this position afterward.
                if stop["model_fill_price"] is not None:
                    known.append(stop["model_fill_price"])
                    possible.append(stop["model_fill_price"])
                continue
            if not terminal:
                known.extend((row.low, row.high))
                possible.extend((row.low, row.high))
                continue
            known.append(row.open)
            possible.extend((row.low, row.high))
            for event in events:
                if event["bar_open_ms"] != stamp or event["kind"] not in TERMINAL | {
                    "partial_target"
                }:
                    continue
                fill = event["model_fill_price"]
                if fill is not None:
                    if not row.low <= fill <= row.high:
                        # The planned-level/no-gap model can have returns even
                        # when OHLC cannot verify its supposed exit path.
                        unavailable = "planned_fill_outside_observed_exit_bar"
                        break
                    known.append(fill)
        if unavailable:
            result.append(
                DiagnosticExcursion(
                    attempt=attempt,
                    status="unavailable",
                    reason=unavailable,
                    adverse_return_lower_percent=None,
                    adverse_return_upper_percent=None,
                    favorable_return_lower_percent=None,
                    favorable_return_upper_percent=None,
                )
            )
            continue
        sign = Decimal(1 if direction == "long" else -1)
        actual = [sign * (value - price) / price * 100 for value in known]
        full = [*actual, *(sign * (value - price) / price * 100 for value in possible)]
        result.append(
            DiagnosticExcursion(
                attempt=attempt,
                status="bounded",
                adverse_return_lower_percent=min(Decimal(0), *full),
                adverse_return_upper_percent=min(Decimal(0), *actual),
                favorable_return_lower_percent=max(Decimal(0), *actual),
                favorable_return_upper_percent=max(Decimal(0), *full),
            )
        )
    return tuple(result)
