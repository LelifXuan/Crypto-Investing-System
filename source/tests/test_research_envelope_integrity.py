"""Geometric relation proofs, immutable restart and source-bound projections."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from math import ceil

import pytest
from test_research_envelope import CHANNEL, RECTANGLE, envelope_history
from test_research_swing import OPEN, START, prefix, swing_history
from test_research_swing_lifecycle import append_bar, capture, engine_for, lifecycle

from app.schemas.research import ResearchCandle
from app.schemas.research_envelope import EnvelopeFrame, EnvelopeLine, ExactRatio, envelope_frame_id
from app.services.research_envelope import (
    advance_envelope_frame,
    build_envelope_frame,
    project_envelope_frame,
    restore_envelope_frame,
)
from app.services.research_envelope_relations import envelope_relations


def relation_fixture():
    source = lifecycle(envelope_history())
    model = build_envelope_frame(source).models[0]
    return model, source.source_checkpoint.context


def rectangle(
    model, context, *, identity, first_index=0, lower=100, upper=200, slope=0, bias="flat"
):
    origin, duration = context.origin_open_ms, context.series.duration_ms
    lines = {
        side: EnvelopeLine(
            role=side,
            origin_open_ms=origin,
            duration_ms=duration,
            price=ExactRatio.of(price),
            slope_per_bar=ExactRatio.of(slope),
        )
        for side, price in (("upper", upper), ("lower", lower))
    }
    return model.model_copy(
        update={
            "model_id": "research-envelope:" + identity * 64,
            "first_open_ms": origin + first_index * duration,
            "upper": lines["upper"],
            "lower": lines["lower"],
            "tolerance": ExactRatio.of(1),
            "slope_bias": bias,
            "phase": "valid",
        }
    )


def test_opposing_slope_nested_geometry_requires_time_and_full_band_dominance_even_same_degree():
    model, context = relation_fixture()
    outer = rectangle(model, context, identity="a", lower=100, upper=300, slope=1, bias="up")
    inner = rectangle(
        model, context, identity="b", first_index=40, lower=290, upper=310, slope=-1, bias="down"
    )
    (relation,) = envelope_relations([outer, inner], context)
    assert (
        relation.kind == "nested" and relation.geometry_contains == relation.time_contains == "left"
    )
    assert relation.opposing_slope
    assert outer.degree == inner.degree  # Strength names did not manufacture this relation.
    for index in range(40, context.closed_bars):
        at = context.origin_open_ms + index * context.series.duration_ms
        assert (
            outer.lower.at(at) - 1
            <= inner.lower.at(at) - 1
            <= inner.upper.at(at) + 1
            <= outer.upper.at(at) + 1
        )


def test_time_containment_without_geometric_containment_is_never_a_parent_claim():
    model, context = relation_fixture()
    first = rectangle(model, context, identity="a", lower=100, upper=120)
    disjoint = rectangle(model, context, identity="b", first_index=40, lower=200, upper=220)
    assert not envelope_relations([first, disjoint], context)
    overlap = rectangle(model, context, identity="c", first_index=40, lower=110, upper=130)
    (relation,) = envelope_relations([first, overlap], context)
    assert relation.kind == "overlap" and relation.geometry_contains == "none"
    assert relation.time_contains == "left"
    # A contained strip with the same observed time span is not a nested scale.
    broad = rectangle(model, context, identity="d", lower=90, upper=140)
    (relation,) = envelope_relations([first, broad], context)
    assert relation.kind == "contained" and relation.time_contains == "equal"


def test_whole_interval_comparison_rejects_containment_when_a_sloping_edge_exits_before_now():
    model, context = relation_fixture()
    outer = rectangle(model, context, identity="a", lower=100, upper=300, slope=1, bias="up")
    inner = rectangle(
        model, context, identity="b", first_index=40, lower=230, upper=250, slope=-1, bias="down"
    )
    (relation,) = envelope_relations([outer, inner], context)
    assert relation.kind == "overlap" and relation.geometry_contains == "none"
    assert relation.overlap_last_open_ms.value() < context.last_open_ms


def test_overlap_is_solved_between_bar_opens_without_float_rounding():
    model, context = relation_fixture()
    duration, origin = context.series.duration_ms, context.origin_open_ms
    context = context.model_copy(
        update={
            "closed_bars": 11,
            "last_open_ms": origin + 10 * duration,
            "event_time_ms": origin + 11 * duration,
        }
    )
    left = rectangle(model, context, identity="a", lower=100, upper=110)
    right = rectangle(model, context, identity="b", lower=123, upper=133, slope=-2, bias="down")
    (relation,) = envelope_relations([left, right], context)
    # Right lower outer band 122-2x first meets left upper outer band 111 at x=11/2.
    assert relation.overlap_first_open_ms.value() == origin + Fraction(11, 2) * duration
    assert relation.overlap_last_open_ms.value() == context.last_open_ms
    assert relation.geometry_contains == "none"


@pytest.mark.parametrize("cut", [1, 15, 45, 57, 65, 75])
def test_json_restore_and_source_continuation_are_identical_to_fresh_full_history(cut):
    history = envelope_history()
    old_source = lifecycle(prefix(history, cut))
    old = build_envelope_frame(old_source)
    wire = old.model_dump_json()
    parsed = EnvelopeFrame.model_validate_json(wire)
    assert restore_envelope_frame(parsed, old_source).frame(old_source) == old
    full_source = lifecycle(history)
    result = advance_envelope_frame(parsed, old_source, full_source)
    assert result == build_envelope_frame(full_source)
    assert old.model_dump_json() == wire
    assert result.events[: len(old.events)] == old.events
    assert advance_envelope_frame(result, full_source, full_source) == result


@pytest.mark.parametrize("mutation", ["lineage", "product", "asset", "origin", "bar", "clock"])
def test_failed_continuation_or_wrong_source_keeps_old_result(mutation):
    history = envelope_history()
    old_source = lifecycle(prefix(history, 65))
    old = build_envelope_frame(old_source)
    before = deepcopy(old)
    source = lifecycle(history)
    if mutation == "lineage":
        source = lifecycle(history, lineage_id="b" * 64)
    elif mutation in {"product", "asset"}:
        history = history.model_copy(
            update={
                "series": history.series.model_copy(
                    update={mutation: "SWAP" if mutation == "product" else "ETH"}
                )
            }
        )
        source = lifecycle(history)
    elif mutation == "origin":
        source = lifecycle(history.model_copy(update={"candles": history.candles[5:]}))
    elif mutation == "bar":
        bars = list(history.candles)
        bars[20] = bars[20].model_copy(update={"volume": bars[20].volume + 1})
        source = lifecycle(history.model_copy(update={"candles": tuple(bars)}))
    elif mutation == "clock":
        source = lifecycle(
            history.model_copy(update={"received_at": history.received_at - timedelta(seconds=1)})
        )
    with pytest.raises(ValueError, match="continuation_source_mismatch"):
        advance_envelope_frame(old, old_source, source)
    assert old == before and restore_envelope_frame(old, old_source).frame(old_source) == old


@pytest.mark.parametrize(
    "mutation",
    [
        "fit",
        "price",
        "phase",
        "drop_event",
        "event_price",
        "drop_seed",
        "assignment",
        "relation",
        "source_id",
        "duplicate_model",
    ],
)
def test_rehashed_tampering_is_rejected_by_source_replay(mutation):
    source = lifecycle(envelope_history())
    frame = build_envelope_frame(source)
    wire = frame.model_dump(mode="json")
    if mutation == "fit":
        wire["models"][0]["fit_id"] = "0" * 64
    elif mutation == "price":
        wire["models"][0]["upper"]["price"] = {"numerator": "1", "denominator": "1"}
    elif mutation == "phase":
        wire["models"][0]["phase"] = "reclaimed"
    elif mutation == "drop_event":
        wire["events"].pop()
    elif mutation == "event_price":
        event = next(e for e in wire["events"] if e["boundary_price"] is not None)
        event["boundary_price"] = {"numerator": "1", "denominator": "1"}
    elif mutation == "drop_seed":
        wire["seed_assignments"].pop()
    elif mutation == "assignment":
        wire["seed_assignments"][-1]["model_id"] = "research-envelope:" + "0" * 64
    elif mutation == "relation":
        wire["relations"][0]["kind"] = "nested"
    elif mutation == "source_id":
        wire["source_frame_id"] = "swing-reference-frame:" + "0" * 64
    elif mutation == "duplicate_model":
        wire["models"].append(deepcopy(wire["models"][0]))
    from app.schemas.research_swing_lifecycle import digest

    for event in wire["events"]:
        event["event_id"] = "envelope-event:" + digest(
            {key: value for key, value in event.items() if key != "event_id"}
        )
    wire["frame_id"] = envelope_frame_id(wire)
    with pytest.raises(ValueError, match="replay_mismatch"):
        restore_envelope_frame(EnvelopeFrame.model_validate(wire), source)


def test_retest_uses_the_current_sloping_boundary_not_the_old_break_price():
    history = envelope_history(knots=CHANNEL)
    history = history.model_copy(
        update={
            "received_at": history.received_at
            + timedelta(milliseconds=50 * history.series.duration_ms)
        }
    )
    engine = engine_for(history)
    source = capture(engine, history)
    frame = build_envelope_frame(source)
    model = next(m for m in frame.models if m.degree == "local")
    first = (
        ceil(
            model.upper.at(
                source.source_checkpoint.context.last_open_ms + history.series.duration_ms
            )
            + model.tolerance.value()
        )
        + 1
    )
    append_bar(engine, first)
    for _ in range(30):
        open_ms = engine._ledger.candles[-1].ts_open + history.series.duration_ms
        beyond = ceil(model.upper.at(open_ms) + model.tolerance.value()) + 2
        append_bar(engine, beyond)
    # Return to the old break price, now strictly below the rising boundary band.
    append_bar(engine, first)
    final = build_envelope_frame(capture(engine, history))
    current = next(m for m in final.models if m.model_id == model.model_id)
    assert current.phase == "reclaimed" and current.retest_held_close_ms is None


def test_display_windows_filter_original_models_without_refitting_or_retiming():
    source = lifecycle(envelope_history())
    frame = build_envelope_frame(source)
    before = frame.model_dump_json()
    for window in (12, 24, 60, 120, 240, 480):
        first = max(
            frame.source.origin_open_ms,
            frame.source.last_open_ms - (window - 1) * frame.source.series.duration_ms,
        )
        projection = project_envelope_frame(
            frame, first_open_ms=first, last_open_ms=frame.source.last_open_ms
        )
        assert projection.frame_id == frame.frame_id
        assert all(model in frame.models for model in projection.models)
        assert all(relation in frame.relations for relation in projection.relations)
    assert frame.model_dump_json() == before
    for first, last in (
        (True, frame.source.last_open_ms),
        (frame.source.origin_open_ms, frame.source.last_open_ms + 1),
        (frame.source.origin_open_ms - 1, frame.source.last_open_ms),
        (frame.source.last_open_ms, frame.source.origin_open_ms),
    ):
        with pytest.raises(ValueError, match="projection_window_invalid"):
            project_envelope_frame(frame, first_open_ms=first, last_open_ms=last)


def test_unbounded_projection_without_boundary_contacts_is_not_current_geometry_or_a_market_break():
    history = envelope_history(knots=RECTANGLE)
    history = history.model_copy(
        update={
            "received_at": history.received_at
            + timedelta(milliseconds=100 * history.series.duration_ms),
        }
    )
    engine = engine_for(history)
    initial = build_envelope_frame(capture(engine, history))
    model = next(m for m in initial.models if m.degree == "local")
    span = (model.seed_last_open_ms - model.first_open_ms) // history.series.duration_ms + 1
    for _ in range(span):
        append_bar(engine, 130)
    before = build_envelope_frame(capture(engine, history))
    assert next(m for m in before.models if m.model_id == model.model_id).phase == "valid"
    append_bar(engine, 130)
    final = build_envelope_frame(capture(engine, history))
    current = next(m for m in final.models if m.model_id == model.model_id)
    assert current.phase == "unverified"
    assert current.break_close_ms is None
    events = [e for e in final.events if e.model_id == model.model_id]
    assert events[-1].kind == "projection_unverified"
    append_bar(engine, 999)
    later = build_envelope_frame(capture(engine, history))
    assert [e for e in later.events if e.model_id == model.model_id] == events


def test_actual_confirmed_candles_keep_an_internal_decline_inside_a_rising_outer_channel():
    history = swing_history()
    values = [Decimal(100)] * 20
    # Slow outer swings, then a shorter correction. Distinct time scales arise
    # from candles and confirmed anchors, not labels assigned to test models.
    for targets, steps in (
        ((280, 100, 298, 118, 316, 136, 334, 154, 352, 172), 18),
        ((270, 250, 264, 244, 258, 238, 252, 232, 246, 226), 4),
    ):
        for target in targets:
            start = values[-1]
            values.extend(
                start + (Decimal(target) - start) * i / steps for i in range(1, steps + 1)
            )
    values.extend([values[-1]] * 4)
    candles = tuple(
        ResearchCandle(
            ts_open=OPEN + i * history.series.duration_ms,
            open=value,
            close=value,
            high=value + 1,
            low=value - 1,
            volume="10",
            quote_volume=value * 10,
            closed=True,
        )
        for i, value in enumerate(values)
    )
    history = history.model_copy(
        update={
            "candles": candles,
            "received_at": START
            + timedelta(milliseconds=(len(candles) + 30) * history.series.duration_ms),
        }
    )
    engine = engine_for(history)
    frame = build_envelope_frame(capture(engine, history))
    outer = next(m for m in frame.models if m.degree == "major" and m.family == "ascending_channel")
    inner = next(
        m for m in frame.models if m.degree == "local" and m.family == "descending_channel"
    )
    assert outer.phase == inner.phase == "valid"
    assert any(
        r.kind == "nested"
        and r.opposing_slope
        and {r.left_id, r.right_id} == {outer.model_id, inner.model_id}
        for r in frame.relations
    )
    next_open = engine._ledger.candles[-1].ts_open + history.series.duration_ms
    close = ceil(inner.upper.at(next_open) + inner.tolerance.value()) + 1
    append_bar(engine, close)
    after = {m.model_id: m for m in build_envelope_frame(capture(engine, history)).models}
    assert after[inner.model_id].phase == "closed_break"
    assert after[outer.model_id].phase == "valid"
    assert after[outer.model_id].fit_id == outer.fit_id
