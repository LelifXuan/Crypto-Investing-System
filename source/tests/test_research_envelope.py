"""Causal multi-model envelopes use actual confirmed pivots and fixed boundaries."""

from copy import deepcopy
from decimal import Context, Decimal, localcontext
from fractions import Fraction
from math import ceil, floor

import pytest
from test_research_swing import prefix, swing_history
from test_research_swing_lifecycle import append_bar, capture, engine_for, lifecycle

from app.schemas.research_envelope import ExactRatio
from app.services.research_envelope import advance_envelope_frame, build_envelope_frame
from app.services.research_envelope_geometry import classify, fit_seed, geometry_identity

CHANNEL = (148, 112, 154, 118, 160, 124, 166, 130, 172, 136, 178, 142)
RECTANGLE = (148, 112, 148, 112, 148, 112, 148, 112, 148, 112)
EXAMPLES = {
    "ascending_channel": CHANNEL,
    "rectangle": RECTANGLE,
    "ascending_triangle": (166, 112, 166, 124, 166, 136, 166, 142),
    "symmetric_triangle": (214, 70, 202, 82, 190, 94, 178, 106, 166, 118),
    "rising_wedge": (148, 100, 160, 118, 172, 136, 184, 154, 196, 172),
    "broadening_triangle": (130, 112, 148, 106, 166, 100, 184, 94, 202, 88),
    "ascending_broadening_wedge": (148, 112, 166, 118, 184, 124, 202, 130, 220, 136),
}
MIRROR = {
    "ascending_channel": "descending_channel",
    "rectangle": "rectangle",
    "ascending_triangle": "descending_triangle",
    "symmetric_triangle": "symmetric_triangle",
    "rising_wedge": "falling_wedge",
    "broadening_triangle": "broadening_triangle",
    "ascending_broadening_wedge": "descending_broadening_wedge",
}


def envelope_history(*, knots=CHANNEL, mirror=False, scale="1", **kwargs):
    history = swing_history(knots=knots, **kwargs)
    factor = Decimal(scale)
    bars = []
    for bar in history.candles:
        values = {
            name: (
                300 - getattr(bar, "low" if name == "high" else "high" if name == "low" else name)
            )
            if mirror
            else getattr(bar, name)
            for name in ("open", "high", "low", "close")
        }
        values = {key: value * factor for key, value in values.items()}
        bars.append(bar.model_copy(update={**values, "quote_volume": values["close"] * 10}))
    return history.model_copy(update={"candles": tuple(bars)})


@pytest.mark.parametrize("asset", ["BTC", "ETH", "HYPE", "OKB"])
@pytest.mark.parametrize("timeframe", ["4h", "1d"])
@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
def test_prefixes_keep_formed_models_fits_events_and_seed_decisions(asset, timeframe, scale):
    history = envelope_history(asset=asset, timeframe=timeframe, scale=scale)
    source = lifecycle(history)
    full = build_envelope_frame(source)
    assert full.models
    models = {m.model_id: m for m in full.models}
    for length in range(30, len(history.candles), 7):
        partial_source = lifecycle(prefix(history, length))
        current = build_envelope_frame(partial_source)
        at = current.source.event_time_ms
        assert current.events == tuple(e for e in full.events if e.close_ms <= at)
        assert current.rejected_seeds == tuple(
            r for r in full.rejected_seeds if r.observed_close_ms <= at
        )
        assert current.seed_assignments == tuple(
            a for a in full.seed_assignments if a.observed_close_ms <= at
        )
        assert {m.model_id for m in current.models} == {
            m.model_id for m in full.models if m.formed_close_ms <= at
        }
        for model in current.models:
            later = models[model.model_id]
            assert (model.fit_id, model.geometry_id, model.upper, model.lower, model.tolerance) == (
                later.fit_id,
                later.geometry_id,
                later.upper,
                later.lower,
                later.tolerance,
            )
            assert later.touch_anchor_ids[: len(model.touch_anchor_ids)] == model.touch_anchor_ids
    assert (
        full.source_frame_id == source.frame_id and full.source == source.source_checkpoint.context
    )


@pytest.mark.parametrize("family", EXAMPLES)
@pytest.mark.parametrize("mirror", [False, True])
def test_named_families_use_geometric_definitions_without_implied_break_direction(family, mirror):
    history = envelope_history(knots=EXAMPLES[family], mirror=mirror)
    source = lifecycle(history)
    frame = build_envelope_frame(source)
    expected = MIRROR[family] if mirror else family
    models = [m for m in frame.models if m.family == expected]
    assert models, [(r.reason, r.first_violation_close_ms) for r in frame.rejected_seeds]
    anchors = {a.anchor_id: a for layer in source.source_checkpoint.layers for a in layer.anchors}
    for model in models:
        assert model.interpretation == "geometry_validity_is_not_trend_or_trade_activation"
        assert model.formed_close_ms == anchors[model.seed_anchor_ids[-1]].confirmed_close_ms
        assert model.first_open_ms == anchors[model.seed_anchor_ids[0]].point.open_ms
        assert model.fit_id and model.geometry_id
        seed = [anchors[i] for i in model.seed_anchor_ids]
        assert (
            sum(a.point.kind == "high" for a in seed)
            == sum(a.point.kind == "low" for a in seed)
            == 3
        )
        assert all(a.confirmed_close_ms <= model.formed_close_ms for a in seed)
        assert "target" not in model.model_dump() and "probability" not in model.model_dump()


def test_identical_affine_fits_keep_one_live_episode_per_degree_and_append_new_touches():
    history = envelope_history()
    source = lifecycle(history)
    frame = build_envelope_frame(source)
    assert len(frame.models) == 3
    assert len(frame.seed_assignments) > len(frame.models)
    assert all(m.phase == "valid" and len(m.touch_anchor_ids) > 6 for m in frame.models)
    assert len({m.geometry_id for m in frame.models}) == len({m.fit_id for m in frame.models}) == 1
    assert len(frame.relations) == 3 and all(r.kind == "equivalent" for r in frame.relations)
    for model in frame.models:
        shifted_upper = model.upper.model_copy(
            update={
                "origin_open_ms": model.upper.origin_open_ms + history.series.duration_ms,
                "price": ExactRatio.of(
                    model.upper.at(model.upper.origin_open_ms + history.series.duration_ms)
                ),
            }
        )
        assert geometry_identity(shifted_upper, model.lower) == model.geometry_id


@pytest.mark.parametrize("side", ["upper", "lower"])
@pytest.mark.parametrize("pending_first", [False, True])
def test_closed_break_and_later_band_retest_then_loss_do_not_move_the_fit(side, pending_first):
    history = envelope_history(knots=RECTANGLE)
    engine = engine_for(history)
    source = capture(engine, history)
    frame = build_envelope_frame(source)
    model = next(m for m in frame.models if m.degree == "local")
    original_fit = (model.fit_id, model.upper, model.lower, model.tolerance)
    line = getattr(model, side)
    key, tol = line.at(source.source_checkpoint.context.last_open_ms), model.tolerance.value()
    beyond = ceil(key + tol) + 1 if side == "upper" else floor(key - tol) - 1
    inside = floor(key - tol) - 1 if side == "upper" else ceil(key + tol) + 1
    low, high = min(inside, beyond), max(inside, beyond)
    stages = [(beyond, low, high, "closed_break")]
    if pending_first:
        stages.append((int(key), low, high, "retest_pending"))
    stages += [(beyond, low, high, "retest_held"), (inside, inside, inside, "reclaimed")]
    for close, lo, hi, phase in stages:
        previous_source = source
        at = append_bar(engine, close, low=lo, high=hi)
        source = capture(engine, history)
        previous_frame = deepcopy(frame)
        frame = advance_envelope_frame(frame, previous_source, source)
        assert frame == build_envelope_frame(source)
        current = next(m for m in frame.models if m.model_id == model.model_id)
        assert current.phase == phase
        assert (current.fit_id, current.upper, current.lower, current.tolerance) == original_fit
        assert frame.events[: len(previous_frame.events)] == previous_frame.events
        if phase == "closed_break":
            assert current.retest_touch_close_ms is None and current.retest_held_close_ms is None
            assert [
                e.kind for e in frame.events if e.model_id == model.model_id and e.close_ms == at
            ] == ["closed_break"]
    append_bar(engine, beyond)
    final = build_envelope_frame(capture(engine, history))
    assert next(m for m in final.models if m.model_id == model.model_id).phase == "reclaimed"


def test_expired_convergence_is_not_reintroduced_and_previous_close_breach_is_not_forgotten():
    history = envelope_history(knots=(178, 100, 166, 112, 154, 124, 142, 130, 136, 130))
    frame = build_envelope_frame(lifecycle(history))
    assert any(r.reason == "narrow_or_expired" for r in frame.rejected_seeds)
    assert not frame.models
    # Isolate the fit's admission rule using a real accepted source seed.
    history = envelope_history(knots=RECTANGLE)
    source = lifecycle(history)
    accepted = build_envelope_frame(source).models[0]
    all_anchors = {
        a.anchor_id: a for layer in source.source_checkpoint.layers for a in layer.anchors
    }
    seed = [all_anchors[i] for i in accepted.seed_anchor_ids]
    bars = list(
        b for b in history.candles if accepted.first_open_ms <= b.ts_open < accepted.formed_close_ms
    )
    original = bars[2]
    bars[2] = original.model_copy(
        update={"open": Decimal(999), "high": Decimal(1000), "close": Decimal(999)}
    )
    fit, reason, violation = fit_seed(seed, bars, history.series.duration_ms)
    assert fit is None and reason == "prebroken"
    assert violation == original.ts_open + history.series.duration_ms < accepted.formed_close_ms


@pytest.mark.parametrize(
    "upper,lower,expected",
    [
        (0, 0, "rectangle"),
        (3, 3, "ascending_channel"),
        (-3, -3, "descending_channel"),
        (0, 4, "ascending_triangle"),
        (-4, 0, "descending_triangle"),
        (-4, 4, "symmetric_triangle"),
        (2, 5, "rising_wedge"),
        (-5, -2, "falling_wedge"),
        (5, -2, "broadening_triangle"),
        (5, 2, "ascending_broadening_wedge"),
        (-2, -5, "descending_broadening_wedge"),
        (0, 0.5, "rectangle"),
    ],
)
def test_geometry_names_are_symmetric_and_have_explicit_flat_parallel_thresholds(
    upper, lower, expected
):
    # Test numbers here are geometric drift inputs; use exact textual fractions.
    assert classify(Fraction(str(upper)), Fraction(str(lower)), Fraction(1))[0] == expected


def test_exact_rationals_reject_float_and_unreduced_wire_and_ignore_caller_decimal_context():
    for value in (0.1, True, False):
        with pytest.raises(ValueError, match="requires_exact"):
            ExactRatio.of(value)
    with pytest.raises(ValueError, match="not_canonical"):
        ExactRatio(numerator="2", denominator="4")
    history = envelope_history(scale="0.000001")
    source = lifecycle(history)
    expected = build_envelope_frame(source)
    with localcontext(Context(prec=5)):
        assert build_envelope_frame(source) == expected
