"""Causal comparisons, independent momentum prefixes and exact swing/level clocks."""

import hashlib
import random
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal, localcontext

import pytest
from pydantic import ValidationError
from test_research_momentum import projection

from app.schemas.research_divergence import ResearchDivergenceFrame, divergence_kind
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_divergence import (
    _anchors,
    _ema_series,
    _histogram_index,
    _wave_kinds,
    divergence_frame,
    divergence_series,
    histogram_context,
)
from app.services.research_momentum import momentum_frame
from app.services.research_price import _ema, analyze_history


def prices():
    # Two lower price lows, separated by an actual bounce. All values are exact.
    knots = ((0, 100), (39, 100), (60, 68), (75, 90), (90, 67), (104, 100), (120, 85))
    result = []
    with localcontext() as context:
        context.prec = 40
        for (a, av), (b, bv) in zip(knots, knots[1:], strict=False):
            for i in range(a, b):
                result.append(Decimal(av) + Decimal(bv - av) * (i - a) / (b - a))
    result.append(Decimal(85))
    return result


def history_case(n=104, *, mirror=False, touch=False, shift_days=0, **kwargs):
    values = prices()[:n]
    if mirror:
        values = [200 - v for v in values]
    snapshot, history = projection(values, **kwargs)
    rows = list(history.candles)
    if touch and n > 91:
        for i in (89, 91):
            rows[i] = rows[i].model_copy(update={"high": Decimal(90)})
        rows[90] = rows[90].model_copy(update={"high": Decimal(89)})
    delta = timedelta(days=shift_days)
    if shift_days:
        rows = [b.model_copy(update={"ts_open": b.ts_open + shift_days * 86_400_000}) for b in rows]
    history = history.model_copy(
        update={"candles": tuple(rows), "received_at": history.received_at + delta}
    )
    return reanalyze(snapshot, history), history


def reanalyze(snapshot, history):
    analysis = ResearchPriceAnalysis.model_validate(
        analyze_history(
            history, now=history.received_at, formula_version=snapshot.analysis.formula_version
        )
    )
    return snapshot.model_copy(
        update={
            "analysis": analysis,
            "published_at": history.received_at,
            "snapshot_id": "research-price:"
            + hashlib.sha256(analysis.input_hash.encode()).hexdigest(),
        }
    )


def event(frame, second=90):
    matches = [e for e in frame.events if e.first.index == 60 and e.second.index == second]
    assert len(matches) == 1, [(e.first.index, e.second.index) for e in frame.events]
    return matches[0]


@pytest.mark.parametrize("n", [1, 14, 15, 20, 33, 34, 35, 61, 91, 104])
def test_full_series_matches_original_published_momentum_at_each_prefix(n):
    snapshot, history = history_case(n)
    original = momentum_frame(snapshot, history).current
    series = divergence_series([b.close for b in history.candles])
    assert series["rsi14"][-1] == original.rsi.value
    assert series["macd_dif"][-1] == original.macd.line
    assert series["macd_histogram"][-1] == original.macd.histogram


@pytest.mark.parametrize(
    "role,a,b,x,y,kind",
    [
        ("support", 100, 90, 20, 30, "regular_bullish"),
        ("resistance", 100, 110, 80, 70, "regular_bearish"),
        ("support", 100, 110, 30, 20, "hidden_bullish"),
        ("resistance", 100, 90, 70, 80, "hidden_bearish"),
        ("support", 100, 100, 20, 30, "none"),
        ("support", 100, 90, 20, 20, "none"),
        ("support", 100, 90, None, 20, "none"),
    ],
)
def test_four_geometries_equal_and_missing_are_distinct(role, a, b, x, y, kind):
    assert divergence_kind(role, a, b, x, y) == kind


def test_candidate_confirmation_and_frozen_formation_do_not_repaint():
    frames = [divergence_frame(*history_case(n), expiry_bars=120) for n in (91, 92, 93, 104)]
    events = [event(f) for f in frames]
    assert [e.pending_right_bars for e in events] == [2, 1, 0, 0]
    assert [e.lifecycle for e in events[:2]] == ["candidate", "candidate"]
    assert len({e.event_id for e in events}) == 1
    assert events[2].formed_close_ms == events[2].second.open_ms + 3 * frames[2].series.duration_ms
    assert events[2].histogram == events[3].histogram
    assert events[2].metrics == events[3].metrics
    assert events[3].lifecycle == "price_confirmed"
    assert events[3].neckline.price == 90
    assert any(m.kind == "regular_bullish" for m in events[3].metrics)


@pytest.mark.parametrize("mirror", [False, True])
def test_regular_bullish_and_bearish_real_calculations_are_symmetric(mirror):
    result = event(divergence_frame(*history_case(mirror=mirror), expiry_bars=120))
    expected = "regular_bearish" if mirror else "regular_bullish"
    assert result.metrics[0].kind == result.metrics[2].kind == expected
    # This path deliberately has a DIF/RSI divergence without a same-bar
    # histogram divergence. They must not be collapsed into one MACD flag.
    assert result.metrics[1].kind == "none"
    assert result.lifecycle == "price_confirmed"


def test_close_failure_is_retained_and_does_not_resurrect():
    snap, history = history_case()
    bars = list(history.candles)
    bars[-3] = bars[-3].model_copy(
        update={"open": Decimal(60), "high": Decimal(60), "low": Decimal(60), "close": Decimal(60)}
    )
    history = history.model_copy(update={"candles": tuple(bars)})
    snap = reanalyze(snap, history)
    result = event(divergence_frame(snap, history, expiry_bars=120))
    assert result.lifecycle == "invalidated"
    assert result.invalidation_close_ms == bars[-3].ts_open + snap.analysis.series.duration_ms
    assert result.confirmation_close_ms is not None
    assert bars[-1].close > result.neckline.price


def test_expiry_preserves_prior_confirmation_and_never_scans_later_prices():
    result = event(divergence_frame(*history_case(), expiry_bars=1))
    assert result.lifecycle == "expired"
    assert result.confirmation_close_ms is None
    assert result.expiry_close_ms == result.formed_close_ms + 14_400_000


def test_wave_area_is_never_completed_using_future_values_or_a_gap():
    _, history = projection([100] * 12)
    bars, duration = history.candles, history.series.duration_ms
    values = [
        Decimal(v) if v is not None else None for v in [0, -4, -3, 0, 1, 0, -2, -1, -1, 0, None, -1]
    ]
    early = histogram_context(values, bars, 1, 6, 8, duration)
    assert early.peak_relation == "contracting"
    assert early.area_relation == "partial_wave"
    assert early.second_wave.complete_at_ms is None
    completed = histogram_context(values, bars, 1, 6, 9, duration)
    assert completed.area_relation == "smaller"
    assert completed.first_wave.area_abs == 7 and completed.second_wave.area_abs == 4
    assert completed.second_wave.mean_abs != completed.second_wave.peak_abs
    with_gap = histogram_context(values, bars, 1, 11, 11, duration)
    assert with_gap.second_wave.left_censored and with_gap.area_relation == "partial_wave"
    data = early.model_dump(mode="json")
    data["area_relation"] = "smaller"
    with pytest.raises(ValidationError, match="partial_wave"):
        type(early).model_validate(data)


def test_reference_ema_and_fib_only_use_data_closed_before_contact_bar():
    snapshot, history = history_case(touch=True)
    result = event(divergence_frame(snapshot, history, expiry_bars=120))
    assert result.contacts
    assert any(c.kind.startswith("fib_") for c in result.contacts)
    assert any(c.kind == "ema" for c in result.contacts)
    for contact in result.contacts:
        assert contact.basis_close_ms <= result.second.open_ms
        if contact.kind == "ema":
            period = int(contact.label[3:])
            assert contact.lower == Decimal(
                _ema([b.close for b in history.candles[:90]], period)["value"]
            )
        assert all(a.confirmed_at_ms <= contact.basis_close_ms for a in contact.fib_anchors)


def test_daily_reference_uses_native_last_closed_day_before_4h_contact():
    snap, history = history_case(touch=True, shift_days=100)
    daily = projection([80] * 116, timeframe="1d")
    result = divergence_frame(snap, history, daily_reference=daily)
    assert result.daily_reference_status == "projected"
    contacts = [c for c in event(result).contacts if c.source_series.timeframe == "1d"]
    assert contacts
    for contact in contacts:
        assert contact.basis_close_ms <= event(result).second.open_ms
        assert contact.lower == contact.upper == 80
        assert contact.basis_close_ms % 86_400_000 == 0
    with pytest.raises(ValueError, match="market_mismatch"):
        divergence_frame(
            snap, history, daily_reference=projection([80] * 116, timeframe="1d", asset="ETH")
        )


def test_precision_profile_limits_and_identity_guards():
    snapshot, history = history_case()
    with pytest.raises(ValueError, match="identity_invalid"):
        divergence_frame(snapshot, history.model_copy(update={"source_url": "https://example.com"}))
    with pytest.raises(ValueError, match="limit_invalid"):
        divergence_frame(snapshot, history, limit=True)
    with pytest.raises(ValueError, match="expiry_invalid"):
        divergence_frame(snapshot, history, expiry_bars=0)
    expected = divergence_frame(snapshot, history)
    with localcontext() as context:
        context.prec, context.rounding = 8, ROUND_DOWN
        assert divergence_frame(snapshot, history) == expected
    data = expected.model_dump(mode="json")
    data["confidence"] = "0.9"
    with pytest.raises(ValidationError, match="extra_forbidden"):
        ResearchDivergenceFrame.model_validate(data)


def test_equal_flat_prices_do_not_invent_pivots_or_rsi_and_future_data_is_not_read():
    frame = divergence_frame(*projection([100] * 80))
    assert not frame.events and frame.checked_pairs == frame.matched_events == 0
    for n in (90, 91, 92):
        snap, history = history_case(n)
        confirmed, _, _ = _anchors(history.candles, snap.analysis.series.duration_ms)
        assert all(p.index != 90 for p in confirmed)


@pytest.mark.parametrize("mirror", [False, True])
def test_hidden_divergence_uses_actual_price_wicks_and_same_bar_histogram(mirror):
    snapshot, history = history_case(mirror=mirror)
    bars = list(history.candles)
    field = "high" if mirror else "low"
    for index, value in ((60, 50), (90, 60)):
        bars[index] = bars[index].model_copy(
            update={field: Decimal(200 - value if mirror else value)}
        )
    history = history.model_copy(update={"candles": tuple(bars)})
    snapshot = reanalyze(snapshot, history)
    current = event(divergence_frame(snapshot, history, expiry_bars=120))
    assert current.metrics[1].kind == ("hidden_bearish" if mirror else "hidden_bullish")
    assert current.metrics[0].kind == current.metrics[2].kind == "none"
    assert current.first.price == getattr(bars[60], field)
    assert current.second.price == getattr(bars[90], field)


def test_indexed_wave_prefix_is_identical_to_fresh_prefix_and_signs_stay_separate():
    _, history = projection([100] * 12)
    bars, duration = history.candles, history.series.duration_ms
    values = [Decimal(v) for v in [0, -4, -3, 0, 1, 0, -2, -1, -1, 0, 2, 1]]
    index = _histogram_index(values)
    for cutoff in range(6, 12):
        assert histogram_context(
            values, bars, 1, 6, cutoff, duration, indexed=index
        ) == histogram_context(values[: cutoff + 1], bars[: cutoff + 1], 1, 6, cutoff, duration)
    frame = event(divergence_frame(*history_case(), expiry_bars=120))
    histogram = histogram_context(values, bars, 1, 6, 9, duration)
    classified = _wave_kinds(histogram, frame.first, frame.second)
    assert classified.peak_kind == classified.area_kind == "regular_bullish"
    positive = _wave_kinds(
        histogram_context([v.copy_negate() for v in values], bars, 1, 6, 9, duration),
        frame.first,
        frame.second,
    )
    assert positive.peak_kind == positive.area_kind == "none"


def test_high_precision_reference_seed_matches_existing_operation_order():
    values = [Decimal("100.1234567890123456789012345678901234567890123456789012345678901")]
    values.extend(Decimal(99 + i % 3) for i in range(700))
    observed = _ema_series(values)
    for period in (12, 30, 60, 90, 144, 169, 576, 676):
        assert observed[period][-1] == Decimal(_ema(values, period)["value"])


def test_dual_role_bar_is_ambiguous_and_cannot_create_arbitrary_anchor_pairs():
    snapshot, history = history_case()
    bars = list(history.candles)
    bars[75] = bars[75].model_copy(update={"low": Decimal(40), "high": Decimal(150)})
    history = history.model_copy(update={"candles": tuple(bars)})
    frame = divergence_frame(reanalyze(snapshot, history), history)
    assert frame.ambiguous_anchor_count > 0
    assert not any(e.first.index == 60 and e.second.index == 90 for e in frame.events)


def test_unavailable_profile_gap_and_precision_never_become_neutral_divergences():
    assert (
        divergence_frame(*history_case(formula="crypto-price-v1")).status == "unsupported_profile"
    )
    snapshot, history = history_case()
    gapped = history.model_copy(update={"candles": history.candles[:40] + history.candles[41:]})
    result = divergence_frame(reanalyze(snapshot, gapped), gapped)
    assert result.status == "history_gapped" and not result.events
    bars = list(history.candles)
    bars[80] = bars[80].model_copy(update={"low": Decimal("0." + "1" * 65)})
    imprecise = history.model_copy(update={"candles": tuple(bars)})
    result = divergence_frame(reanalyze(snapshot, imprecise), imprecise)
    assert result.status == "unsupported_precision" and not result.events


def test_forged_contact_source_confirmation_or_future_anchor_is_rejected():
    frame = divergence_frame(*history_case(touch=True), expiry_bars=120)
    original = frame.model_dump(mode="json")
    for field, value, error in [
        ("source_snapshot_id", "research-price:" + "f" * 64, "contact_source_changed"),
        ("source_input_hash", "f" * 64, "contact_source_changed"),
        ("basis_close_ms", frame.event_time_ms + frame.series.duration_ms, "lookahead"),
    ]:
        data = frame.model_dump(mode="json")
        next(e for e in data["events"] if e["contacts"])["contacts"][0][field] = value
        with pytest.raises(ValidationError, match=error):
            ResearchDivergenceFrame.model_validate(data)
    assert original == frame.model_dump(mode="json")


def test_wave_peak_only_divergence_is_retained_when_dif_and_same_bar_values_disagree():
    # Fixed counterexample, not a sampled calibration or parameter search.
    rng, value, values = random.Random(3), 500, []
    for _ in range(160):
        value += rng.randrange(-6, 7)
        values.append(value)
    snapshot, history = projection(values)
    full = divergence_frame(snapshot, history, limit=64)
    result = next(e for e in full.events if (e.first.index, e.second.index) == (116, 133))
    assert all(m.kind == "none" for m in result.metrics)
    assert result.histogram.peak_kind == "regular_bullish"
    assert result.histogram.area_kind == "none"
    clipped = divergence_frame(snapshot, history, limit=1)
    assert len(clipped.events) == 1 and clipped.omitted_older_events == full.matched_events - 1
