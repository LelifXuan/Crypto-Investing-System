"""Causality, exact inputs and projection invariants of the new swing kernel."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, Inexact, localcontext

import pytest
from pydantic import ValidationError

from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.schemas.research_swing import ResearchSwingFrame
from app.services.research_swing import CausalSwingEngine, build_swing_frame, project_swing_frame

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
OPEN = (START - EPOCH).days * 86_400_000


def swing_history(*, knots=None, asset="BTC", timeframe="4h", scale="1"):
    knots = knots or (130, 118, 160, 100, 148, 106, 172, 112, 142, 94, 154, 100)
    values = [Decimal(100)] * 20
    for target in knots:
        origin = values[-1]
        step = (Decimal(target) - origin) / 6
        values.extend(origin + step * i for i in range(1, 7))
    values.extend([values[-1]] * 4)
    series = ResearchSeries(asset=asset, product="SPOT", timeframe=timeframe)
    scale = Decimal(scale)
    candles = tuple(
        ResearchCandle(
            ts_open=OPEN + index * series.duration_ms,
            open=value * scale,
            high=(value + 1) * scale,
            low=(value - 1) * scale,
            close=value * scale,
            volume="10",
            quote_volume=value * scale * 10,
            closed=True,
        )
        for index, value in enumerate(values)
    )
    return ResearchHistory(
        series=series,
        candles=candles,
        received_at=START + timedelta(milliseconds=(len(candles) + 10) * series.duration_ms),
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )


def frame(history):
    return build_swing_frame(
        history, as_of=history.received_at, reconstructed_at=history.received_at
    )


def prefix(history, length):
    return history.model_copy(update={"candles": history.candles[:length]})


def evidence_before(full, at):
    return [tuple(a for a in layer.anchors if a.confirmed_close_ms <= at) for layer in full.layers]


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("timeframe", ["4h", "1d"])
@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
def test_prefixes_have_exactly_the_anchors_known_without_future_bars(asset, timeframe, scale):
    history = swing_history(asset=asset, timeframe=timeframe, scale=scale)
    full = frame(history)
    before = deepcopy(full)
    for length in range(18, len(history.candles), 7):
        current = frame(prefix(history, length))
        assert [layer.anchors for layer in current.layers] == evidence_before(
            full, current.event_time_ms
        )
        assert current.transitions == tuple(
            event for event in full.transitions if event.close_ms <= current.event_time_ms
        )
        assert current.source_available_at == history.received_at
        assert current.knowledge_basis == "historical_reconstruction_not_past_publications"
    assert full == before
    assert all(layer.anchors for layer in full.layers)
    wire = full.model_dump(mode="json")
    assert isinstance(wire["layers"][0]["anchors"][0]["point"]["price"], str)


def test_every_bar_stream_and_fresh_prefix_reconstruction_agree():
    history = swing_history()
    engine = CausalSwingEngine(history.series)
    previous = None
    for length, bar in enumerate(history.candles, 1):
        engine.append(bar)
        streamed = engine.frame(
            source_url=history.source_url,
            source_available_at=history.received_at,
            as_of=history.received_at,
            reconstructed_at=history.received_at,
        )
        assert streamed == frame(prefix(history, length))
        if previous:
            for old, new in zip(previous.layers, streamed.layers, strict=True):
                assert new.anchors[: len(old.anchors)] == old.anchors
                assert new.legs[: len(old.legs)] == old.legs
            assert streamed.transitions[: len(previous.transitions)] == previous.transitions
        previous = streamed


def test_tail_replacement_is_explicit_and_cannot_rewrite_confirmed_local_turn():
    history = swing_history(knots=(130, 124, 160, 100, 148, 106))
    full = frame(history)
    local, _, major = full.layers
    assert len(local.anchors) > len(major.anchors) > 0
    assert local.anchors[0].point.price == Decimal(131)
    assert major.anchors[0].point.price == Decimal(161)
    replacement = next(
        e for e in full.transitions if e.degree == "major" and e.kind == "candidate_replaced"
    )
    assert replacement.previous_point_id == local.anchors[0].point.point_id
    assert replacement.point == major.anchors[0].point
    assert major.anchors[0].confirmed_close_ms > replacement.close_ms
    # A provisional tail is not itself a confirmed swing anchor.
    assert all(a.point.point_id != major.candidate.point.point_id for a in major.anchors)


def test_atr_uses_first_14_prior_close_true_ranges_and_confirmation_is_delayed():
    history = swing_history(knots=(130, 100))
    bars = list(history.candles[:17])
    for index, value in ((14, 130), (15, 120), (16, 110)):
        bars[index] = bars[index].model_copy(
            update={
                "open": Decimal(value),
                "high": Decimal(value + 1),
                "low": Decimal(value - 1),
                "close": Decimal(value),
            }
        )
    history = history.model_copy(update={"candles": tuple(bars)})
    assert all(layer.candidate is None for layer in frame(prefix(history, 16)).layers)
    current = frame(history)
    with localcontext(Context(prec=50)):
        expected = Decimal(13 * 2 + 31) / 14
    for layer in current.layers:
        candidate = layer.candidate
        assert candidate.point.open_ms == bars[14].ts_open
        assert candidate.point.atr == expected
        assert candidate.point.local_confirmed_close_ms == bars[16].ts_open + (
            history.series.duration_ms
        )
        assert not layer.anchors


@pytest.mark.parametrize("low,confirmed", [("138.0001", False), ("138", True), ("137.9999", True)])
def test_frozen_reversal_threshold_is_inclusive_without_float_epsilon(low, confirmed):
    history = prefix(swing_history(), 23)
    bars = []
    for index, old in enumerate(history.candles):
        close = "112" if index <= 14 else "139"
        bars.append(
            ResearchCandle(
                ts_open=old.ts_open,
                open=close,
                close=close,
                high="140" if index == 14 else close,
                low=low if index == 20 else close,
                volume="1",
                quote_volume="100",
                closed=True,
            )
        )
    result = frame(history.model_copy(update={"candles": tuple(bars)}))
    local, intermediate, major = result.layers
    assert bool(local.anchors) is confirmed
    if confirmed:
        assert local.anchors[0].point.price == Decimal(140)
        assert local.anchors[0].point.atr == Decimal(2)
        assert local.anchors[0].reversal_threshold == Decimal(2)
    assert not intermediate.anchors and not major.anchors


def test_reversal_threshold_stays_frozen_when_later_volatility_increases():
    history = swing_history(knots=(130, 118, 160, 100))
    before_history = prefix(history, 28)
    before = frame(before_history)
    bars = list(before_history.candles)
    for high, low in ((129, "0.5"), (128, 1)):
        bars.append(
            ResearchCandle(
                ts_open=bars[-1].ts_open + history.series.duration_ms,
                open="100",
                high=str(high),
                low=str(low),
                close="100",
                volume="1",
                quote_volume="100",
                closed=True,
            )
        )
    after = frame(history.model_copy(update={"candles": tuple(bars)}))
    for old, new in zip(before.layers, after.layers, strict=True):
        assert old.candidate is not None
        assert new.candidate == old.candidate


def test_dual_extreme_bar_does_not_invent_intrabar_high_low_order():
    history = prefix(swing_history(), 24)
    bars = list(history.candles)
    for index in range(len(bars)):
        bars[index] = bars[index].model_copy(
            update={
                "open": Decimal(100),
                "close": Decimal(100),
                "high": Decimal(130 if index == 20 else 101),
                "low": Decimal(70 if index == 20 else 99),
            }
        )
    result = frame(history.model_copy(update={"candles": tuple(bars)}))
    assert all(not layer.anchors and layer.candidate is None for layer in result.layers)
    assert len(result.ambiguous_bars) == 1
    assert result.ambiguous_bars[0].open_ms == bars[20].ts_open


def test_dual_extreme_bar_updates_existing_tail_but_cannot_confirm_its_own_reverse():
    history = swing_history()
    bars = list(history.candles[:28])
    for index in range(28, 35):
        bars.append(
            ResearchCandle(
                ts_open=OPEN + index * history.series.duration_ms,
                open="100",
                close="100",
                high="201" if index == 32 else "101",
                low="20" if index == 32 else "99",
                volume="1",
                quote_volume="100",
                closed=True,
            )
        )
    ambiguous = frame(history.model_copy(update={"candles": tuple(bars)}))
    assert len(ambiguous.ambiguous_bars) == 1
    for layer in ambiguous.layers:
        assert not layer.anchors
        assert layer.candidate.point.price == Decimal(201)
    for value in (100, 90, 80, 90, 100):
        bars.append(
            ResearchCandle(
                ts_open=bars[-1].ts_open + history.series.duration_ms,
                open=str(value),
                high=str(value + 1),
                low=str(value - 1),
                close=str(value),
                volume="1",
                quote_volume="100",
                closed=True,
            )
        )
    later = frame(history.model_copy(update={"candles": tuple(bars)}))
    for layer in later.layers:
        assert layer.anchors[0].point.price == Decimal(201)
        assert layer.anchors[0].confirmed_close_ms > ambiguous.event_time_ms


def test_equal_extrema_are_not_arbitrarily_tiebroken():
    history = prefix(swing_history(), 24)
    bars = tuple(
        bar.model_copy(
            update={
                "open": Decimal(100),
                "close": Decimal(100),
                "high": Decimal(120 if index in (19, 20) else 101),
                "low": Decimal(99),
            }
        )
        for index, bar in enumerate(history.candles)
    )
    result = frame(history.model_copy(update={"candles": bars}))
    assert all(not layer.anchors and layer.candidate is None for layer in result.layers)
    assert not result.ambiguous_bars


def test_no_turn_and_atr_warmup_are_distinct_from_a_market_direction():
    history = prefix(swing_history(), 20)
    assert {layer.state for layer in frame(prefix(history, 14)).layers} == {"atr_warming"}
    result = frame(history)
    assert {layer.state for layer in result.layers} == {"awaiting_turn"}
    assert all(not layer.anchors for layer in result.layers)
    assert result.interpretation == "swing_evidence_not_patterns_or_trade_permission"


def test_decimal_context_and_equivalent_decimal_spelling_do_not_change_identity():
    history = swing_history()
    expected = frame(history)
    spelled = history.model_dump(mode="json")
    for bar in spelled["candles"]:
        for name in ("open", "high", "low", "close", "volume", "quote_volume"):
            bar[name] = format(Decimal(bar[name]), ".8f")
    with localcontext(Context(prec=6)) as context:
        context.traps[Inexact] = True
        assert frame(history) == expected
        assert frame(ResearchHistory.model_validate(spelled)) == expected


@pytest.mark.parametrize("mutation", ["float", "bad_ohlc", "gap", "duplicate", "forming", "digits"])
def test_bad_append_is_atomic_and_can_be_followed_by_the_correct_next_bar(mutation):
    history = swing_history()
    engine = CausalSwingEngine(history.series)
    for bar in history.candles[:35]:
        engine.append(bar)
    arguments = dict(
        source_url=history.source_url,
        source_available_at=history.received_at,
        as_of=history.received_at,
        reconstructed_at=history.received_at,
    )
    before = engine.frame(**arguments)
    bar = history.candles[35]
    changes = {
        "float": {"close": 100.1},
        "bad_ohlc": {"low": Decimal(1000)},
        "gap": {"ts_open": bar.ts_open + history.series.duration_ms},
        "duplicate": {"ts_open": history.candles[34].ts_open},
        "forming": {"closed": False},
        "digits": {"volume": Decimal("1.12345678901234567890123456789012345")},
    }[mutation]
    with pytest.raises(ValueError):
        engine.append(bar.model_copy(update=changes))
    assert engine.frame(**arguments) == before
    engine.append(bar)
    assert engine.frame(**arguments) == frame(prefix(history, 36))


def test_historical_correction_changes_later_lineage_without_mutating_old_evidence():
    history = swing_history()
    original = frame(history)
    before = deepcopy(original)
    bars = list(history.candles)
    correction_index = 55
    bars[correction_index] = bars[correction_index].model_copy(
        update={"high": bars[correction_index].high + Decimal("0.25")}
    )
    revised = frame(history.model_copy(update={"candles": tuple(bars)}))
    at = bars[correction_index].ts_open + history.series.duration_ms
    assert original.frame_id != revised.frame_id
    for old, new in zip(original.layers, revised.layers, strict=True):
        assert tuple(a for a in old.anchors if a.confirmed_close_ms < at) == tuple(
            a for a in new.anchors if a.confirmed_close_ms < at
        )
        assert any(a.confirmed_close_ms >= at for a in new.anchors)
        assert not {a.anchor_id for a in old.anchors if a.confirmed_close_ms >= at} & {
            a.anchor_id for a in new.anchors if a.confirmed_close_ms >= at
        }
    assert original == before


def test_display_windows_preserve_full_anchor_coordinates_and_do_not_refit(monkeypatch):
    history = swing_history(knots=(130, 118, 160, 100, 148, 106) * 8)
    full = frame(history)
    before = deepcopy(full)
    monkeypatch.setattr(
        CausalSwingEngine, "append", lambda *_: pytest.fail("display must not recalculate")
    )
    source_anchors = {a.anchor_id: a for layer in full.layers for a in layer.anchors}
    source_legs = {leg.leg_id: leg for layer in full.layers for leg in layer.legs}
    for size in (60, 120, 240):
        projection = project_swing_frame(
            full, first_open_ms=history.candles[-size].ts_open, last_open_ms=full.last_open_ms
        )
        assert projection.frame_id == full.frame_id
        assert projection.legs
        assert all(a == source_anchors[a.anchor_id] for a in projection.anchors)
        assert all(leg == source_legs[leg.leg_id] for leg in projection.legs)
        assert any(a.point.open_ms < projection.first_open_ms for a in projection.anchors)
    assert full == before


def test_shifted_source_origin_is_a_new_reconstruction_not_a_display_change():
    history = swing_history()
    original = frame(history)
    shifted = frame(history.model_copy(update={"candles": history.candles[10:]}))
    assert original.origin_open_ms != shifted.origin_open_ms
    assert original.frame_id != shifted.frame_id
    assert not {a.anchor_id for layer in original.layers for a in layer.anchors} & {
        a.anchor_id for layer in shifted.layers for a in layer.anchors
    }


def test_unfinished_tail_is_excluded_but_interior_hole_and_unknown_source_are_rejected():
    history = swing_history()
    last = history.candles[-1]
    forming = last.model_copy(
        update={"ts_open": last.ts_open + history.series.duration_ms, "closed": False}
    )
    assert frame(history.model_copy(update={"candles": (*history.candles, forming)})) == frame(
        history
    )
    interior = list(history.candles)
    interior[20] = interior[20].model_copy(update={"closed": False})
    with pytest.raises(ValueError, match="interior"):
        frame(history.model_copy(update={"candles": tuple(interior)}))
    with pytest.raises(ValueError, match="not_known"):
        build_swing_frame(
            history,
            as_of=history.received_at - timedelta(milliseconds=1),
            reconstructed_at=history.received_at,
        )


def test_wire_schema_rejects_wrong_comparison_and_backdated_confirmation():
    result = frame(swing_history())
    wire = result.model_dump(mode="json")
    assert ResearchSwingFrame.model_validate(wire) == result
    wire["layers"][0]["anchors"][0]["relation"] = "HH"
    with pytest.raises(ValidationError, match="comparison_invalid"):
        ResearchSwingFrame.model_validate(wire)
    wire = result.model_dump(mode="json")
    anchor = wire["layers"][0]["anchors"][0]
    anchor["confirmed_close_ms"] = anchor["point"]["local_confirmed_close_ms"]
    with pytest.raises(ValidationError, match="clock_invalid"):
        ResearchSwingFrame.model_validate(wire)


@pytest.mark.parametrize("mutation", ["candidate_clock", "threshold", "ledger", "leg", "profile"])
def test_wire_schema_rejects_disconnected_or_future_evidence(mutation):
    wire = frame(swing_history()).model_dump(mode="json")
    layer = wire["layers"][0]
    if mutation == "candidate_clock":
        layer["candidate"]["point"]["local_confirmed_close_ms"] += 1
    elif mutation == "threshold":
        layer["anchors"][0]["reversal_threshold"] = "999"
    elif mutation == "ledger":
        wire["transitions"] = wire["transitions"][1:]
    elif mutation == "leg":
        layer["legs"][0]["span_bars"] += 1
    else:
        layer["atr_multiple"] = "10"
    with pytest.raises(ValidationError):
        ResearchSwingFrame.model_validate(wire)


def test_observation_cutoff_actual_reconstruction_and_source_receipt_have_separate_clocks():
    history = swing_history()
    actual = history.received_at + timedelta(days=100)
    result = build_swing_frame(history, as_of=history.received_at, reconstructed_at=actual)
    assert result.as_of == history.received_at
    assert result.reconstructed_at == actual
    with pytest.raises(ValueError, match="reconstruction_clock"):
        build_swing_frame(
            history,
            as_of=history.received_at,
            reconstructed_at=history.received_at - timedelta(milliseconds=1),
        )
    early = START + timedelta(milliseconds=history.series.duration_ms * 3)
    false_receipt = history.model_copy(update={"received_at": early})
    with pytest.raises(ValueError, match="frame_clock_invalid"):
        build_swing_frame(false_receipt, as_of=actual, reconstructed_at=actual)


def test_future_closed_bar_is_rejected_instead_of_becoming_a_historical_confirmation():
    history = swing_history()
    before_last_close = START + timedelta(
        milliseconds=history.series.duration_ms * (len(history.candles) - 1)
    )
    history = history.model_copy(update={"received_at": before_last_close})
    with pytest.raises(ValueError, match="future_closed_bar"):
        build_swing_frame(history, as_of=before_last_close, reconstructed_at=before_last_close)
