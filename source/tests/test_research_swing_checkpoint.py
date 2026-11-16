"""Restart and rolling inputs must preserve the fixed-origin evidence lineage."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

import pytest
from test_research_swing import frame, prefix, swing_history

from app.schemas.research_swing_checkpoint import SwingRestartState
from app.services.research_swing import CausalSwingEngine
from app.services.research_swing_continuation import (
    SwingContinuationError,
    advance_swing_checkpoint,
)


def clocks(history):
    return dict(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=history.received_at,
        reconstructed_at=history.received_at,
    )


def checkpoint(history):
    engine = CausalSwingEngine(history.series)
    for bar in history.candles:
        engine.append(bar)
    return engine.checkpoint(**clocks(history))


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("timeframe", ["4h", "1d"])
@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
def test_restart_across_atr_seed_fractal_and_confirmed_turn_boundaries(asset, timeframe, scale):
    history = swing_history(asset=asset, timeframe=timeframe, scale=scale)
    expected = frame(history)
    for cut in (1, 2, 4, 5, 13, 14, 15, 16, 18, 19, 20, 25, 28, 33, 64, 95):
        state = checkpoint(prefix(history, cut))
        wire = state.model_dump_json()
        restored = CausalSwingEngine.restore(SwingRestartState.model_validate_json(wire))
        assert restored.checkpoint(**clocks(history)) == state
        for bar in history.candles[cut:]:
            restored.append(bar)
        assert restored.frame(**clocks(history)) == expected
        assert state.model_dump_json() == wire


def test_every_bar_can_restart_then_continue_without_moving_a_previous_anchor():
    history = swing_history()
    state = checkpoint(prefix(history, 1))
    for count in range(2, len(history.candles) + 1):
        previous = state
        engine = CausalSwingEngine.restore(state)
        engine.append(history.candles[count - 1])
        state = engine.checkpoint(**clocks(history))
        assert engine.frame(**clocks(history)) == frame(prefix(history, count))
        for old, new in zip(previous.layers, state.layers, strict=True):
            assert new.anchors[: len(old.anchors)] == old.anchors


@pytest.mark.parametrize("window", [1, 5, 20, 40])
def test_rolling_overlaps_resume_the_original_model_and_all_confirmed_evidence(window):
    history = swing_history(knots=(130, 118, 160, 100, 148, 106) * 5)
    state = checkpoint(prefix(history, 50))
    original_origin = state.context.origin_open_ms
    for end in range(55, len(history.candles), 5):
        old = deepcopy(state)
        first = max(0, state.context.closed_bars - window)
        incoming = history.model_copy(update={"candles": history.candles[first:end]})
        result = advance_swing_checkpoint(
            state, incoming, as_of=history.received_at, reconstructed_at=history.received_at
        )
        assert result.status == "advanced" and result.appended_bars == 5
        assert result.overlap_bars == window
        state = result.checkpoint
        assert state.context.origin_open_ms == original_origin
        assert CausalSwingEngine.restore(state).frame(**clocks(history)) == frame(
            prefix(history, end)
        )
        assert old.context.frame_id == result.previous_frame_id
        for previous, current in zip(old.layers, state.layers, strict=True):
            assert current.anchors[: len(previous.anchors)] == previous.anchors


def test_equivalent_decimal_text_and_forming_tail_do_not_change_confirmed_identity():
    history = swing_history()
    state = checkpoint(prefix(history, 70))
    incoming = history.model_copy(update={"candles": history.candles[40:70]})
    data = incoming.model_dump(mode="json")
    for bar in data["candles"]:
        for name in ("open", "high", "low", "close", "volume", "quote_volume"):
            bar[name] = str(Decimal(bar[name]).quantize(Decimal("0.00000001")))
    incoming = type(history).model_validate(data)
    forming = history.candles[70].model_copy(update={"closed": False})
    incoming = incoming.model_copy(update={"candles": (*incoming.candles, forming)})
    result = advance_swing_checkpoint(
        state, incoming, as_of=history.received_at, reconstructed_at=history.received_at
    )
    assert result.status == "unchanged" and result.appended_bars == 0
    assert result.checkpoint == state


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("old_high", "history_revised"),
        ("old_volume", "history_revised"),
        ("gap", "history_gapped"),
        ("missing_overlap", "overlap_missing"),
        ("old_window", "stale_source_window"),
        ("product", "source_mismatch"),
        ("asset", "source_mismatch"),
        ("timeframe", "source_mismatch"),
        ("source", "source_mismatch"),
        ("clock", "clock_invalid"),
        ("forming_interior", "unfinished_interior"),
    ],
)
def test_invalid_continuation_keeps_the_whole_last_known_good_checkpoint(mutation, code):
    history = swing_history()
    state = checkpoint(prefix(history, 70))
    before = state.model_dump_json()
    bars = list(history.candles[10:80])
    incoming = history.model_copy(update={"candles": tuple(bars)})
    if mutation == "old_high":
        bars[0] = bars[0].model_copy(update={"high": bars[0].high + Decimal("0.1")})
    elif mutation == "old_volume":
        bars[0] = bars[0].model_copy(update={"volume": bars[0].volume + 1})
    elif mutation == "gap":
        bars.pop(50)
    elif mutation == "missing_overlap":
        bars = list(history.candles[70:80])
    elif mutation == "old_window":
        bars = list(history.candles[10:50])
    elif mutation in {"product", "asset", "timeframe"}:
        incoming = incoming.model_copy(
            update={
                "series": incoming.series.model_copy(
                    update={
                        mutation: {"product": "SWAP", "asset": "ETH", "timeframe": "1d"}[mutation]
                    }
                )
            }
        )
        if mutation == "timeframe":
            # Valid daily timestamps, so the mismatch is checked at the market
            # boundary rather than rejected by the history alignment parser.
            bars = [
                b.model_copy(
                    update={"ts_open": history.candles[0].ts_open + i * incoming.series.duration_ms}
                )
                for i, b in enumerate(bars)
            ]
    elif mutation == "source":
        incoming = incoming.model_copy(update={"source_url": "https://example.invalid/other"})
    elif mutation == "clock":
        incoming = incoming.model_copy(
            update={"received_at": state.context.source_available_at - timedelta(milliseconds=1)}
        )
    else:
        bars[-2] = bars[-2].model_copy(update={"closed": False})
    incoming = incoming.model_copy(update={"candles": tuple(bars)})
    with pytest.raises(SwingContinuationError, match=code):
        advance_swing_checkpoint(
            state, incoming, as_of=history.received_at, reconstructed_at=history.received_at
        )
    assert state.model_dump_json() == before
    valid = history.model_copy(update={"candles": history.candles[60:80]})
    assert (
        advance_swing_checkpoint(
            state, valid, as_of=history.received_at, reconstructed_at=history.received_at
        ).checkpoint.context.frame_id
        == frame(prefix(history, 80)).frame_id
    )


def test_late_bad_new_bar_does_not_partially_commit_a_valid_prefix():
    history = swing_history()
    state = checkpoint(prefix(history, 70))
    bars = list(history.candles[60:80])
    bars[-1] = bars[-1].model_copy(
        update={"volume": Decimal("1.12345678901234567890123456789012345")}
    )
    incoming = history.model_copy(update={"candles": tuple(bars)})
    before = state.model_dump_json()
    with pytest.raises(ValueError, match="precision_unsupported"):
        advance_swing_checkpoint(
            state, incoming, as_of=history.received_at, reconstructed_at=history.received_at
        )
    assert state.model_dump_json() == before


def test_backfill_before_fixed_origin_and_future_closed_receipt_cannot_be_merged():
    history = swing_history()
    state = checkpoint(history.model_copy(update={"candles": history.candles[10:70]}))
    with pytest.raises(SwingContinuationError, match="precedes_origin"):
        advance_swing_checkpoint(
            state, history, as_of=history.received_at, reconstructed_at=history.received_at
        )
    at_70 = history.received_at - timedelta(
        milliseconds=(len(history.candles) + 10 - 70) * history.series.duration_ms
    )
    partial = prefix(history, 70).model_copy(update={"received_at": at_70})
    state = checkpoint(partial)
    incoming = history.model_copy(
        update={
            "candles": history.candles[60:80],
            "received_at": at_70 + timedelta(milliseconds=9 * history.series.duration_ms),
        }
    )
    with pytest.raises(SwingContinuationError, match="future_closed_bar"):
        advance_swing_checkpoint(
            state, incoming, as_of=history.received_at, reconstructed_at=history.received_at
        )


@pytest.mark.parametrize("mutation", ["atr", "buffer_hash", "seed", "layer_state", "ledger"])
def test_invalid_restart_state_is_rejected_before_it_can_be_resumed(mutation):
    history = swing_history()
    state = checkpoint(prefix(history, 18 if mutation == "seed" else 70))
    data = state.model_dump(mode="json")
    if mutation == "atr":
        data["atr"] = data["buffer"][-1]["atr"] = str(Decimal(data["atr"]) + 1)
    elif mutation == "buffer_hash":
        data["bar_hashes"][-1] = "0" * 64
    elif mutation == "seed":
        data["seed_true_ranges"][-1] = str(Decimal(data["seed_true_ranges"][-1]) + 1)
    elif mutation == "layer_state":
        data["layers"][0]["state"] = "awaiting_turn"
    else:
        data["transitions"] = data["transitions"][1:]
    forged = SwingRestartState.model_validate(data)
    with pytest.raises(ValueError):
        CausalSwingEngine.restore(forged)
