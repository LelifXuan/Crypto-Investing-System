"""Independent server projection after the policy and price sources are verified."""

from datetime import UTC, datetime, timedelta

from app.schemas.research_fomc_context import FomcMarketContext
from app.schemas.research_fomc_reading import ResearchFomcReading
from app.services.research_macro_reading import at, number

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def unavailable():
    return ResearchFomcReading(
        status="unavailable",
        asOf=None,
        events=(),
        changeKind="not_compared",
        nativeComparison="not_compared",
        summary="",
        details="",
        references=(),
    )


def _window(reaction, state, cutoff, when, stale):
    series = reaction.series
    blank = dict(
        timeframe=series.timeframe,
        status="unavailable",
        text="—",
        percentChange=None,
        beforeAt=None,
        afterAt=None,
    )
    if (series.asset, series.product) != (state["asset"], state["product"]):
        return blank
    if reaction.event_time != when:
        return blank
    if reaction.status != "observed":
        first = EPOCH + (((when - EPOCH) // timedelta(hours=4)) + 1) * timedelta(hours=4)
        awaiting = (
            series.timeframe == "4h" and reaction.status == "not_yet_closed" and cutoff < first
        )
        return {
            **blank,
            "status": "awaiting_close"
            if awaiting
            else "coverage_gap"
            if reaction.status == "not_yet_closed"
            else reaction.status,
            "text": "等待首个收盘" if awaiting else "—",
        }
    if (
        max(
            reaction.source_available_at,
            reaction.source_published_at,
            EPOCH + timedelta(milliseconds=reaction.after_close_ms),
        )
        > cutoff
    ):
        return blank
    view = next(
        (
            v.get("snapshot")
            for v in state["data"]["prices"]
            if v["series"]["timeframe"] == series.timeframe
            and (v["series"]["asset"], v["series"]["product"]) == (series.asset, series.product)
        ),
        None,
    )
    if not stale and (
        not view
        or view["snapshot_id"] != reaction.snapshot_id
        or view["analysis"]["input_hash"] != reaction.input_hash
        or view["history_document"] != reaction.history_document
        or at(view["analysis"]["available_at"]) != reaction.source_available_at
        or at(view["published_at"]) != reaction.source_published_at
    ):
        return blank
    sign = (reaction.percent_change > 0) - (reaction.percent_change < 0)
    text = (
        "持平"
        if not sign
        else f"{'上涨' if sign > 0 else '下跌'}{number(abs(reaction.percent_change))}%"
    )
    return dict(
        timeframe=series.timeframe,
        status="observed",
        text=text,
        percentChange=reaction.percent_change,
        beforeAt=reaction.before_close_ms,
        afterAt=reaction.after_close_ms,
    )


def _native(state, latest, cutoff):
    raw = state.get("macroContext")
    if not latest or state.get("macroContextError") or not raw:
        return "not_compared"
    if at(raw.get("as_of")) != at(state["data"]["generated_at"]):
        return "not_compared"
    source = next((v for v in raw.get("sources", []) if v.get("source") == "fed_policy"), {})
    record = next(iter(source.get("facts", [])), {})
    fact = record.get("fact", {})
    if (fact.get("metric"), fact.get("source"), fact.get("unit"), fact.get("formula_version")) != (
        "fed_target_range",
        "federal_reserve",
        "percentage_points",
        "fed-policy-document-v1",
    ):
        return "not_compared"
    clocks = [
        at(fact.get("event_time")),
        at(fact.get("available_at")),
        at(record.get("recorded_at")),
    ]
    if any(value is None or value > cutoff for value in clocks):
        return "not_compared"
    if clocks[0] != latest["publishedAt"] or fact.get("source_url") != latest["sourceUrl"]:
        return "different_event"
    from decimal import Decimal, InvalidOperation

    try:
        values = fact.get("values", {})
        if not isinstance(values.get("lower"), str) or not isinstance(values.get("upper"), str):
            return "not_compared"
        lower, upper = Decimal(values["lower"]), Decimal(values["upper"])
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return "not_compared"
    if not lower.is_finite() or not upper.is_finite():
        return "not_compared"
    return (
        "match"
        if lower == latest["lower"]
        and upper == latest["upper"]
        and fact.get("metadata", {}).get("action") == latest["action"]
        else "conflict"
    )


def _change(context):
    previous, current = context.previous, context.current
    if previous is None:
        return "not_compared"
    before = {event.decision.fact_id: event for event in previous.events}
    added = [event for event in current.events if event.decision.fact_id not in before]
    if added:
        newly = [event for event in added if event.decision.recorded_at > previous.as_of]
        if any(event.decision.published_at > previous.as_of for event in newly):
            return "new_policy_observed"
        if any(
            event.decision.published_at == old.decision.published_at
            for event in newly
            for old in previous.events
        ):
            return "policy_evidence_revised"
        return "history_observation_added" if len(newly) == len(added) else "coverage_changed"
    if len(current.events) != len(previous.events):
        return "coverage_changed"
    for event in current.events:
        old = before[event.decision.fact_id]
        for one, two in zip(event.reactions, old.reactions, strict=True):
            if one.status != two.status:
                return "coverage_changed"
            if one.sample_input_hash != two.sample_input_hash:
                return "price_input_revised"
    return "same_cutoff" if current.as_of == previous.as_of else "same_evidence"


def fomc_reading(state):
    if type(state.get("fomcContextError")) is not bool or "fomcContext" not in state:
        raise ValueError("fomc_capture_flags_invalid")
    if state["fomcContext"] is None:
        return unavailable()
    if state["fomcContext"].get("decision_verification_version") != "registered-fomc-document-v1":
        raise ValueError("fomc_capture_verification_version_invalid")
    context = FomcMarketContext.model_validate(state["fomcContext"])
    cutoff = at(state["data"]["generated_at"])
    current = context.current
    if (
        cutoff is None
        or (context.asset, context.product) != (state["asset"], state["product"])
        or (current.as_of > cutoff or current.as_of < cutoff and not state["fomcContextError"])
    ):
        raise ValueError("fomc_capture_scope_or_clock_invalid")
    stale = state["fomcContextError"] or current.as_of < cutoff
    events = []
    for event in current.events:
        decision = event.decision
        movement = (
            "较上次维持不变"
            if decision.action == "maintain"
            else (
                f"较上次{'上调' if decision.action == 'raise' else '下调'}"
                f"{number(abs(decision.change_basis_points))}基点"
            )
        )
        label = f"{movement}，目标{number(decision.lower)}%–{number(decision.upper)}%"
        events.append(
            dict(
                id=decision.fact_id,
                localDate=str(decision.local_date),
                publishedAt=decision.published_at,
                knownAt=decision.recorded_at,
                action=decision.action,
                lower=decision.lower,
                upper=decision.upper,
                basisPoints=decision.change_basis_points,
                label=label,
                sourceUrl=decision.source_url,
                windows=[
                    _window(r, state, current.as_of, decision.published_at, stale)
                    for r in event.reactions
                ],
            )
        )
    native = _native(state, events[0] if events else None, current.as_of)
    references = []
    for frame in (current, context.previous):
        if frame is not None:
            for event in frame.events:
                references.extend(
                    [
                        event.decision.fact_id,
                        *[r.snapshot_id for r in event.reactions if r.snapshot_id],
                    ]
                )
    details = " ".join(
        f"{event['publishedAt'].strftime('%Y-%m-%d %H:%M')} UTC：{event['label']}；"
        f"4H收盘窗口{event['windows'][0]['text']}，日线收盘窗口{event['windows'][1]['text']}。"
        for event in events
    ) + (" 同次声明的政策记录存在差异。" if native == "conflict" else "")
    return ResearchFomcReading(
        status="last_known"
        if stale
        else "partial"
        if current.issues or (events and current.source_errors)
        else "observed"
        if events
        else "missing",
        asOf=current.as_of,
        events=events,
        changeKind=_change(context),
        nativeComparison=native,
        summary=f"{events[0]['localDate']} FOMC：{events[0]['label']}" if events else "",
        details=details,
        references=list(dict.fromkeys(references)),
    )
