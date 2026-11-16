"""Descriptive closed-bar condition review, never an execution/PnL backtest."""

from datetime import datetime, timezone

from app.schemas.research import ResearchHistory
from app.schemas.research_plan import ResearchPlanReplay, ResearchPlanRevision


def condition_hit(condition, bar):
    value = (
        bar.close
        if condition.kind.startswith("close_")
        else (bar.high if condition.kind.endswith("above") else bar.low)
    )
    return (
        value >= condition.price if condition.kind.endswith("above") else value <= condition.price
    )


def initial_condition_hit(condition, bar):
    """Three-valued observation for a bar already forming at plan creation.

    Close is strictly after creation. A range miss proves no touch; a close
    crossing proves a touch by that close. An extreme-only crossing could
    precede creation, so it cannot establish either a hit or a miss.
    """
    close_hit = (
        bar.close >= condition.price
        if condition.kind.endswith("above")
        else bar.close <= condition.price
    )
    if condition.kind.startswith("close_") or close_hit:
        return close_hit
    return None if condition_hit(condition, bar) else False


def replay_plan(
    revision: ResearchPlanRevision,
    snapshot_id: str,
    history: ResearchHistory,
    as_of,
    superseded_at=None,
):
    terms = revision.request.terms
    duration = history.series.duration_ms

    def micros(value):
        delta = value - datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds

    start_us = micros(revision.recorded_at)
    cutoff = min(as_of, terms.expires_at, superseded_at or as_of)
    if revision.request.status == "closed":
        cutoff = revision.recorded_at
    until_ms = micros(cutoff) // 1000
    v2 = terms.rule_version == "research-plan-conditions-v2"
    # v1 remains byte-compatible. v2 may use the first post-recording close,
    # but never assigns the initial whole-bar extrema to the plan's lifetime.
    first = (
        (start_us // (duration * 1000)) * duration
        if v2
        else ((start_us + duration * 1000 - 1) // (duration * 1000)) * duration
    )
    end = (until_ms // duration) * duration
    expected = max(0, (end - first) // duration)
    bars = [bar for bar in history.candles if bar.closed and first <= bar.ts_open < end]
    notes = ["conditions_only_no_orders_or_actual_returns", "fees_funding_slippage_not_evaluated"]
    if start_us != first * 1000:
        notes.append(
            "initial_partial_bar_close_eligible"
            if v2 and first < end
            else "initial_partial_bar_not_closed_by_cutoff"
            if v2
            else "initial_partial_bar_excluded"
        )
    if until_ms != end:
        notes.append("final_partial_bar_excluded")
    if revision.request.status == "closed":
        notes.append("revision_manually_closed_not_a_fill")
    contiguous = []
    for index, bar in enumerate(bars):
        if bar.ts_open != first + index * duration:
            break
        contiguous.append(bar)
    complete = len(contiguous) == expected
    events = []
    state = "awaiting_trigger"
    data_status = (
        "history_gap"
        if not complete
        else ("complete_closed_intervals" if bars else "no_complete_bar")
    )
    if contiguous:
        for bar in contiguous:
            partial = v2 and bar.ts_open == first and start_us != first * 1000
            observe = initial_condition_hit if partial else condition_hit
            trigger = observe(terms.trigger, bar)
            invalidation = observe(terms.invalidation, bar)
            kind = None
            if trigger is None or invalidation is None:
                state, kind = "ambiguous", "initial_partial_bar_uncertain"
                for name, hit in (("trigger", trigger), ("invalidation", invalidation)):
                    if hit is None:
                        notes.append(f"initial_partial_bar_{name}_touch_time_unknown")
                    elif hit:
                        notes.append(f"initial_partial_bar_{name}_witnessed_at_close")
            elif state == "awaiting_trigger" and trigger and invalidation:
                if terms.trigger.kind.startswith("close_") and terms.invalidation.kind.startswith(
                    "close_"
                ):
                    state, kind = "invalidation_before_trigger", "invalidation"
                    notes.append("same_close_invalidation_blocks_trigger")
                else:
                    state, kind = "ambiguous", "ambiguous_trigger_and_invalidation"
                    notes.append("intrabar_order_cannot_be_inferred_from_ohlc")
            elif invalidation:
                state = (
                    "invalidation_after_trigger"
                    if state == "trigger_observed"
                    else ("invalidation_before_trigger")
                )
                kind = "invalidation"
            elif state == "awaiting_trigger" and trigger:
                state, kind = "trigger_observed", "trigger"
            if kind:
                events.append(
                    {
                        "kind": kind,
                        "bar_open_ms": bar.ts_open,
                        "observed_at_ms": bar.ts_open + duration,
                    }
                )
            if state not in {"awaiting_trigger", "trigger_observed"}:
                break
    if not complete:
        if state in {"awaiting_trigger", "trigger_observed"}:
            state = "insufficient_data"
        else:
            notes.append("data_gap_after_observed_terminal_condition")
    elif state in {"awaiting_trigger", "trigger_observed"}:
        if (superseded_at and superseded_at <= min(as_of, terms.expires_at)) or (
            revision.request.status == "closed"
        ):
            notes.append(f"state_before_version_end:{state}")
            state = "version_ended"
        elif as_of >= terms.expires_at:
            notes.append(f"state_before_expiry:{state}")
            state = "expiry_observed"
    return ResearchPlanReplay(
        revision_id=revision.revision_id,
        evaluation_snapshot_id=snapshot_id,
        as_of=as_of,
        condition_cutoff=cutoff,
        superseded_at=superseded_at,
        expiry_reached=as_of >= terms.expires_at,
        rule_version=terms.rule_version,
        state=state,
        data_status=data_status,
        evaluated_bars=len(contiguous),
        expected_bars=expected,
        events=events,
        notes=notes,
    )
