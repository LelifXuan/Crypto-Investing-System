"""JSON restart, range-index oracle and corrupt evidence must preserve meaning."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

import pytest
from test_research_swing import prefix, swing_history
from test_research_swing_lifecycle import (
    append_bar,
    capture,
    engine_for,
    history_for,
    lifecycle,
    reference,
)

from app.schemas.research_swing_lifecycle import SwingLifecycleFrame, lifecycle_frame_id
from app.services import research_swing_lifecycle as service
from app.services.research_swing_continuation import SwingContinuationError


def resumed(frame, history):
    return service.advance_swing_lifecycles(
        frame, history, as_of=history.received_at, reconstructed_at=history.received_at
    )


@pytest.mark.parametrize("direction", ["up", "down"])
@pytest.mark.parametrize("cut", [1, 5, 14, 15, 20, 30, 44, 53, 65, 70])
def test_json_restart_then_rolling_overlap_equals_fresh_fixed_origin(direction, cut):
    history = history_for(direction)
    state = lifecycle(prefix(history, cut))
    original = state.model_dump_json()
    parsed = SwingLifecycleFrame.model_validate_json(original)
    engine = service.CausalSwingLifecycleEngine.restore(parsed)
    assert capture(engine, history) == state
    end = cut
    for end in range(cut + 7, len(history.candles), 7):
        first = max(0, state.source_checkpoint.context.closed_bars - 5)
        old = state
        state = resumed(state, history.model_copy(update={"candles": history.candles[first:end]}))
        assert state == lifecycle(prefix(history, end))
        assert state.events[: len(old.events)] == old.events
    first = max(0, state.source_checkpoint.context.closed_bars - 1)
    state = resumed(state, history.model_copy(update={"candles": history.candles[first:]}))
    assert state == lifecycle(history)
    assert parsed.model_dump_json() == original


@pytest.mark.parametrize("direction", ["up", "down"])
def test_restart_at_break_equal_pending_hold_and_reclaim_boundaries(direction):
    history = history_for(direction)
    engine = engine_for(history)
    model = reference(capture(engine, history), direction)
    key, sign = model.protected_price, 1 if direction == "down" else -1
    stages = []
    for close, low, high, phase in (
        (key + sign, key - 1, key + 1, "closed_break"),
        (key, key - 1, key + 1, "retest_pending"),
        (key + sign, key + sign, key + sign, "retest_held"),
        (key - sign, key - sign, key - sign, "reclaimed"),
    ):
        append_bar(engine, close, low=low, high=high)
        state = capture(engine, history)
        assert next(m for m in state.references if m.model_id == model.model_id).phase == phase
        wire = state.model_dump_json()
        engine = service.CausalSwingLifecycleEngine.restore(
            SwingLifecycleFrame.model_validate_json(wire)
        )
        assert capture(engine, history) == state
        stages.append(state)
    complete = history.model_copy(update={"candles": tuple(engine._ledger.candles)})
    expected = lifecycle(complete)
    assert stages[-1] == expected
    for state in stages[:-1]:
        overlap = state.source_checkpoint.context.closed_bars - 1
        assert (
            resumed(state, complete.model_copy(update={"candles": complete.candles[overlap:]}))
            == expected
        )


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("overlap", "history_revised"),
        ("product", "source_mismatch"),
        ("asset", "source_mismatch"),
        ("gap", "history_gap"),
        ("no_overlap", "overlap_missing"),
        ("clock", "clock_invalid"),
    ],
)
def test_invalid_continuation_cannot_damage_old_reference_state(mutation, code):
    history = history_for()
    state = lifecycle(prefix(history, 60))
    before = deepcopy(state)
    incoming = history.model_copy(update={"candles": history.candles[55:]})
    if mutation == "overlap":
        bars = list(incoming.candles)
        bars[0] = bars[0].model_copy(update={"volume": bars[0].volume + 1})
        incoming = incoming.model_copy(update={"candles": tuple(bars)})
    elif mutation in {"product", "asset"}:
        series = incoming.series.model_copy(
            update={mutation: "SWAP" if mutation == "product" else "ETH"}
        )
        incoming = incoming.model_copy(update={"series": series})
    elif mutation == "gap":
        incoming = incoming.model_copy(
            update={"candles": incoming.candles[:5] + incoming.candles[6:]}
        )
    elif mutation == "no_overlap":
        incoming = incoming.model_copy(update={"candles": history.candles[60:]})
    elif mutation == "clock":
        incoming = incoming.model_copy(
            update={"received_at": history.received_at - timedelta(seconds=1)}
        )
    with pytest.raises(SwingContinuationError) as error:
        resumed(state, incoming)
    assert code in error.value.code
    assert (
        state == before
        and capture(service.CausalSwingLifecycleEngine.restore(state), history) == state
    )


def broken_then_reclaimed():
    history = history_for()
    engine = engine_for(history)
    model = reference(capture(engine, history), "down")
    append_bar(engine, model.protected_price + 1)
    append_bar(engine, model.protected_price - 1)
    return history, capture(engine, history), model.model_id


@pytest.mark.parametrize(
    "mutation",
    [
        "price",
        "key_anchor",
        "revision",
        "event_candle",
        "event_previous",
        "drop_transient",
        "drop_model",
        "reverse_events",
        "old_source_close",
        "drop_source",
        "duplicate_model",
    ],
)
def test_rehashed_corruption_is_rejected_by_domain_replay_not_only_frame_checksum(mutation):
    history, state, identity = broken_then_reclaimed()
    wire = state.model_dump(mode="json")
    target = next(m for m in wire["references"] if m["model_id"] == identity)
    if mutation == "price":
        target["protected_price"] = str(Decimal(target["protected_price"]) + 1)
    elif mutation == "key_anchor":
        target["protected_anchor_id"] = "swing-anchor:" + "0" * 64
    elif mutation == "revision":
        target["revisions"][0]["observed_close_ms"] += history.series.duration_ms
    elif mutation == "event_candle":
        wire["events"][-1]["candle"]["volume"] = "999"
    elif mutation == "event_previous":
        wire["events"][-1]["previous_close"] = "1"
    elif mutation == "drop_transient":
        wire["events"] = [
            e for e in wire["events"] if e["model_id"] != identity or e["kind"] == "formed"
        ]
        target.update(phase="unbreached", break_close_ms=None, reclaimed_close_ms=None)
    elif mutation == "drop_model":
        wire["references"] = [m for m in wire["references"] if m["model_id"] != identity]
        wire["events"] = [e for e in wire["events"] if e["model_id"] != identity]
    elif mutation == "reverse_events":
        wire["events"].reverse()
    elif mutation == "old_source_close":
        wire["candles"][0].update(open="100.5", close="100.5")
    elif mutation == "drop_source":
        wire["candles"].pop(0)
    elif mutation == "duplicate_model":
        wire["references"].append(deepcopy(target))
    # Update event checksums too, so a bad candle cannot fail only at its ID.
    for event in wire["events"]:
        event["event_id"] = "swing-reference-event:" + service.digest(
            {key: value for key, value in event.items() if key != "event_id"}
        )
    wire["frame_id"] = lifecycle_frame_id(wire)
    with pytest.raises(ValueError):
        parsed = SwingLifecycleFrame.model_validate(wire)
        service.CausalSwingLifecycleEngine.restore(parsed)


def test_deleted_prebroken_proof_and_unhashed_wire_are_rejected():
    history = swing_history(knots=(130, 100, 124, 88, 142, 82))
    frame = lifecycle(history)
    assert frame.rejected_proofs
    wire = frame.model_dump(mode="json")
    wire["rejected_proofs"] = []
    with pytest.raises(ValueError, match="identity_invalid"):
        SwingLifecycleFrame.model_validate(wire)
    wire["frame_id"] = lifecycle_frame_id(wire)
    with pytest.raises(ValueError, match="ledger_replay_mismatch"):
        service.CausalSwingLifecycleEngine.restore(SwingLifecycleFrame.model_validate(wire))


class FullScanIndex(service._PriceIndex):
    """Oracle visits every unfinished reference, ignoring the range optimization."""

    def between(self, low, high):
        return sorted(model for bucket in self.buckets.values() for model in bucket)


def test_price_range_index_matches_full_scan_including_gaps_equal_closes_and_reclaims(monkeypatch):
    history = swing_history(
        knots=(190, 100, 166, 76, 142, 52, 136, 46, 112, 106, 118, 100, 112, 94)
    )
    indexed = engine_for(history)
    extras = [
        (120, 120, 120),
        (119, 118, 121),
        (123, 123, 123),
        (116, 116, 116),
        (167, 167, 167),
        (167, 166, 169),
        (170, 170, 170),
        (160, 160, 160),
    ]
    for close, low, high in extras:
        append_bar(indexed, close, low=low, high=high)
    expected = capture(indexed, history)
    monkeypatch.setattr(service, "_PriceIndex", FullScanIndex)
    full_scan = engine_for(history)
    for close, low, high in extras:
        append_bar(full_scan, close, low=low, high=high)
    assert capture(full_scan, history) == expected
    assert indexed.observation_checks < full_scan.observation_checks
