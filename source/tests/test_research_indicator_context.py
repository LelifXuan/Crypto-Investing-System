"""Independent analytical cases for finite OHLCV context and provenance."""

import hashlib
from decimal import ROUND_DOWN, Decimal, localcontext
from fractions import Fraction

import pytest
from pydantic import ValidationError
from test_research_momentum import close_enough, decimal_fraction, projection

from app.schemas.research import ResearchHistory
from app.schemas.research_indicator_context import ResearchIndicatorContextInputs
from app.schemas.research_price import ResearchPriceAnalysis
from app.services.research_indicator_context import indicator_context_frame
from app.services.research_price import analyze_history


def sample(values, *, volumes=None, wick=0, **kwargs):
    snap, history = projection(values, **kwargs)
    bars = tuple(
        b.model_copy(
            update={
                "high": b.close + Decimal(wick[i] if isinstance(wick, list) else wick),
                "low": b.close - Decimal(wick[i] if isinstance(wick, list) else wick),
                "volume": Decimal(volumes[i]) if volumes is not None else b.volume,
            }
        )
        for i, b in enumerate(history.candles)
    )
    history = history.model_copy(update={"candles": bars})
    analysis = ResearchPriceAnalysis.model_validate(
        analyze_history(history, now=history.received_at)
    )
    snap = snap.model_copy(
        update={
            "analysis": analysis,
            "snapshot_id": "research-price:"
            + hashlib.sha256(analysis.input_hash.encode()).hexdigest(),
        }
    )
    return snap, history


@pytest.mark.parametrize("direction", [1, -1])
def test_first_adx_is_mean_of_actual_dx_and_never_seeded_with_missing_zeros(direction):
    first = indicator_context_frame(*sample([100 + direction * i for i in range(28)]))
    assert first.previous.dmi.adx_status == "insufficient_history"
    assert first.previous.dmi.adx is None
    assert first.current.dmi.dx == first.current.dmi.adx == 100
    assert first.current.dmi.plus_di == (100 if direction == 1 else 0)
    assert first.current.dmi.minus_di == (100 if direction == -1 else 0)
    mature = indicator_context_frame(*sample([100 + direction * i for i in range(60)]))
    assert mature.current.dmi.adx == 100


@pytest.mark.parametrize("count", [1, 5, 6, 8, 9, 14, 15, 19, 20, 27, 28, 49, 50, 99, 100])
def test_full_period_maturity_and_exact_previous_close(count):
    result = indicator_context_frame(*sample([100 + i for i in range(count)]))
    assert result.current.closed_bars == count
    assert (result.previous is not None) == (count > 1)
    for item, minimum in (
        (result.current.dmi, 15),
        (result.current.kdj, 9),
        (result.current.cci, 20),
        (result.current.vwap50, 50),
        (result.current.vwap100, 100),
        (result.current.obv, 6),
    ):
        assert (item.status == "insufficient_history") == (count < minimum)
    assert (result.current.dmi.adx is not None) == (count >= 28)
    if result.previous:
        assert result.current.event_time_ms - result.previous.event_time_ms == 14_400_000


def test_flat_range_is_not_neutral_oscillator_and_differs_from_nonzero_intrabar_range():
    point = indicator_context_frame(*sample([100] * 110)).current
    assert point.dmi.status == "zero_range" and point.dmi.adx is None
    assert point.kdj.status == "flat_range" and point.kdj.k is None
    assert point.cci.status == "flat_typical_price" and point.cci.value is None
    assert point.vwap100.value == 100
    assert point.obv.status == "ready" and point.obv.ratio5 == 0
    ranged = indicator_context_frame(*sample([100] * 40, wick=1)).current
    assert ranged.dmi.status == "ready" and ranged.dmi.dx == ranged.dmi.adx == 0
    assert ranged.kdj.status == "ready" and ranged.kdj.k == ranged.kdj.d == ranged.kdj.j == 50
    assert ranged.cci.status == "flat_typical_price"


def test_j_is_not_clamped_to_zero_one_hundred():
    point = indicator_context_frame(*sample([100 + i for i in range(9)])).current.kdj
    assert point.status == "ready" and point.j > 100
    mirrored = indicator_context_frame(*sample([200 - i for i in range(9)])).current.kdj
    assert mirrored.j < 0
    close_enough(point.j + mirrored.j, Decimal(100))


def test_equal_outside_moves_are_excluded_from_both_directional_legs():
    point = indicator_context_frame(*sample([100] * 40, wick=list(range(1, 41)))).current
    assert point.dmi.plus_di == point.dmi.minus_di == point.dmi.dx == point.dmi.adx == 0


def test_mixed_adx_matches_closed_form_rational_weighting_not_recursive_implementation():
    snap, history = sample([100 + (i * i % 17) for i in range(40)], wick=3)
    tr, plus, minus = [], [], []
    for old, new in zip(history.candles, history.candles[1:], strict=False):
        up, down = Fraction(new.high - old.high), Fraction(old.low - new.low)
        plus.append(max(up, 0) if up > down else Fraction(0))
        minus.append(max(down, 0) if down > up else Fraction(0))
        tr.append(
            max(
                Fraction(new.high - new.low),
                abs(Fraction(new.high - old.close)),
                abs(Fraction(new.low - old.close)),
            )
        )
    decay = Fraction(13, 14)

    def weighted(values, index):
        age = index - 13
        return sum(values[:14]) * decay**age + sum(
            (values[j] * decay ** (index - j) for j in range(14, index + 1)), Fraction(0)
        )

    dx = []
    for index in range(13, len(tr)):
        p, m = weighted(plus, index), weighted(minus, index)
        dx.append(100 * abs(p - m) / (p + m) if p + m else Fraction(0))
    seed = sum(dx[:14]) / 14
    age = len(dx) - 14
    expected = seed * decay**age + sum(
        (dx[j] * decay ** (len(dx) - 1 - j) / 14 for j in range(14, len(dx))), Fraction(0)
    )
    point = indicator_context_frame(snap, history).current.dmi
    close_enough(point.adx, decimal_fraction(expected))
    close_enough(
        point.plus_di,
        decimal_fraction(100 * weighted(plus, len(tr) - 1) / weighted(tr, len(tr) - 1)),
    )


def test_cci_and_rolling_vwap_match_independent_rational_oracles():
    values = [100 + i % 11 for i in range(110)]
    volumes = [1 + i % 7 for i in range(110)]
    result = indicator_context_frame(*sample(values, volumes=volumes, wick=2))
    point = result.current
    mean = sum(Fraction(v) for v in values[-20:]) / 20
    mad = sum(abs(Fraction(v) - mean) for v in values[-20:]) / 20
    close_enough(
        point.cci.value,
        decimal_fraction((Fraction(values[-1]) - mean) / (Fraction(15, 1000) * mad)),
    )
    for count, field in ((50, point.vwap50), (100, point.vwap100)):
        expected = sum(
            Fraction(v * volume)
            for v, volume in zip(values[-count:], volumes[-count:], strict=True)
        ) / sum(volumes[-count:])
        close_enough(field.value, decimal_fraction(expected))
        assert field.volume_sum == sum(volumes[-count:])
    assert point.vwap50.value != sum(map(Decimal, values[-50:])) / 50


def test_obv_ratio_uses_only_last_five_changes_and_does_not_claim_aggressor_flow():
    result = indicator_context_frame(
        *sample([100, 105, 102, 102, 108, 107], volumes=[999, 2, 3, 4, 5, 6])
    )
    point = result.current.obv
    assert point.value == point.delta5 == -2
    assert point.volume_sum5 == 20 and point.ratio5 == Decimal("-0.1")
    assert point.price_change5 == 7
    assert result.previous.obv.status == "insufficient_history"


def test_zero_volume_is_not_zero_vwap_and_is_not_an_observed_obv_balance():
    point = indicator_context_frame(
        *sample([100 + i % 7 for i in range(110)], volumes=[0] * 110)
    ).current
    assert point.vwap100.status == "zero_volume" and point.vwap100.value is None
    assert point.obv.status == "zero_volume" and point.obv.ratio5 is None
    assert point.obv.value == point.obv.delta5 == 0


@pytest.mark.parametrize(
    "value",
    [
        "1.234567890123456789012345678901234567890123456789012345678901234",
        "1234567890123456789012345678901234567890123456789012345678901234",
    ],
)
def test_full_supported_precision_flat_prices_do_not_create_cci_or_vwap_drift(value):
    snap, history = projection([value] * 110)
    # Round-trip validation proves this is valid OHLC, not an unchecked copy.
    history = ResearchHistory.model_validate_json(history.model_dump_json())
    point = indicator_context_frame(snap, history).current
    assert point.cci.status == "flat_typical_price" and point.cci.value is None
    assert point.vwap50.value == point.vwap100.value == Decimal(value)


def test_constant_recurring_hlc3_does_not_create_a_cci_deviation():
    snap, history = projection(["100"] * 110)
    bars = tuple(bar.model_copy(update={"high": Decimal(101)}) for bar in history.candles)
    history = ResearchHistory.model_validate_json(
        history.model_copy(update={"candles": bars}).model_dump_json()
    )
    analysis = ResearchPriceAnalysis.model_validate(
        analyze_history(history, now=history.received_at)
    )
    snap = snap.model_copy(
        update={
            "analysis": analysis,
            "snapshot_id": "research-price:"
            + hashlib.sha256(analysis.input_hash.encode()).hexdigest(),
        }
    )
    point = indicator_context_frame(snap, history).current
    assert point.cci.status == "flat_typical_price"
    close_enough(point.vwap100.value, decimal_fraction(Fraction(301, 3)))


def test_exact_obv_accumulation_preserves_small_residual_after_large_cancellation():
    large, tiny = Decimal("1e40"), Decimal("1e-40")
    point = indicator_context_frame(
        *sample([100, 101, 102, 101, 101, 101], volumes=[0, large, tiny, large, 0, 0])
    ).current.obv
    assert point.value == point.delta5 == tiny
    assert point.ratio5 > 0
    expected = Fraction(tiny) / (2 * Fraction(large) + Fraction(tiny))
    close_enough(point.ratio5, decimal_fraction(expected), tolerance=Decimal("1e-140"))


@pytest.mark.parametrize("factor", [Decimal("0.000000001"), Decimal("10000000")])
def test_price_and_volume_scale_invariance_without_float(factor):
    values = [100 + i % 13 for i in range(110)]
    original = indicator_context_frame(*sample(values, volumes=[3] * 110)).current
    scaled = indicator_context_frame(
        *sample([Decimal(v) * factor for v in values], volumes=[3 * factor] * 110)
    ).current
    for field in ("plus_di", "minus_di", "dx", "adx"):
        close_enough(getattr(original.dmi, field), getattr(scaled.dmi, field))
    close_enough(original.cci.value, scaled.cci.value)
    close_enough(original.kdj.j, scaled.kdj.j)
    close_enough(scaled.vwap50.value / factor, original.vwap50.value)
    close_enough(scaled.obv.ratio5, original.obv.ratio5)


def test_future_candle_does_not_rewrite_previous_point_or_modify_input():
    values = [100 + i % 13 for i in range(110)]
    first = indicator_context_frame(*sample(values))
    snap, history = sample(values + [1000])
    before = history.model_dump_json()
    second = indicator_context_frame(snap, history)
    assert second.previous == first.current
    assert history.model_dump_json() == before
    with localcontext() as context:
        context.prec, context.rounding = 12, ROUND_DOWN
        assert indicator_context_frame(snap, history) == second


@pytest.mark.parametrize("field", ["volume", "high", "close"])
def test_same_scope_but_forged_archived_bytes_are_rejected(field):
    snap, history = sample([100 + i % 5 for i in range(110)])
    bars = list(history.candles)
    bars[5] = bars[5].model_copy(update={field: getattr(bars[5], field) + 1})
    with pytest.raises(ValueError, match="identity_invalid"):
        indicator_context_frame(snap, history.model_copy(update={"candles": tuple(bars)}))


def test_inputs_reject_wrong_volume_unit_and_future_publication():
    snap, history = sample([100 + i % 5 for i in range(110)], product="SWAP")
    frame = indicator_context_frame(snap, history)
    values = dict(
        as_of=snap.published_at,
        four_hour=frame,
        daily_status="not_requested",
        volume_unit="contracts",
    )
    assert ResearchIndicatorContextInputs(**values).volume_unit == "contracts"
    with pytest.raises(ValidationError, match="volume_unit_invalid"):
        ResearchIndicatorContextInputs(**{**values, "volume_unit": "base_asset"})
    with pytest.raises(ValidationError, match="input_not_known"):
        ResearchIndicatorContextInputs(**{**values, "as_of": snap.published_at.replace(year=2025)})


def test_source_profile_gap_and_excessive_precision_have_explicit_statuses():
    snap, history = sample([100] * 40)
    assert (
        indicator_context_frame(
            snap.model_copy(
                update={
                    "analysis": snap.analysis.model_copy(
                        update={"formula_version": "crypto-price-v1"}
                    )
                }
            ),
            history,
        ).status
        == "unsupported_profile"
    )
    tiny = Decimal("1e-65")
    snap, history = sample([tiny] * 40)
    assert indicator_context_frame(snap, history).status == "unsupported_precision"
    # A different source market remains an identity error, never a neutral point.
    wrong = ResearchHistory.model_validate(
        {
            **history.model_dump(mode="json"),
            "series": {**history.series.model_dump(), "asset": "ETH"},
        }
    )
    with pytest.raises(ValueError, match="market_mismatch"):
        indicator_context_frame(snap, wrong)
