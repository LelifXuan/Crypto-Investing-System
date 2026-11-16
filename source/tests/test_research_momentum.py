"""Independent rational/Decimal oracles and immutable momentum input guards."""

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, localcontext
from fractions import Fraction

import pytest
from pydantic import ValidationError

from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.schemas.research_momentum import ResearchMomentumFrame, ResearchMomentumInputs
from app.schemas.research_price import ResearchPriceAnalysis, ResearchPriceSnapshot
from app.services.research_momentum import momentum_frame
from app.services.research_price import analyze_history

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def projection(values, *, timeframe="4h", asset="BTC", product="SPOT", formula="crypto-price-v2"):
    series = ResearchSeries(asset=asset, product=product, timeframe=timeframe)
    start = int(START.timestamp() * 1000)
    rows = tuple(
        ResearchCandle(
            ts_open=start + i * series.duration_ms,
            open=str(value),
            high=str(value),
            low=str(value),
            close=str(value),
            volume="1",
            quote_volume=str(value),
            closed=True,
        )
        for i, value in enumerate(values)
    )
    at = START + timedelta(milliseconds=len(rows) * series.duration_ms, seconds=1)
    history = ResearchHistory(
        series=series,
        candles=rows,
        received_at=at,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    analysis = ResearchPriceAnalysis.model_validate(
        analyze_history(history, now=at, formula_version=formula)
    )
    snapshot = ResearchPriceSnapshot(
        snapshot_id="research-price:" + hashlib.sha256(analysis.input_hash.encode()).hexdigest(),
        published_at=at,
        history_document="a" * 64,
        analysis=analysis,
    )
    return snapshot, history


def frame(values, **kwargs):
    return momentum_frame(*projection(values, **kwargs))


def decimal_fraction(value):
    with localcontext() as context:
        context.prec = 90
        return Decimal(value.numerator) / Decimal(value.denominator)


def close_enough(actual, expected, *, tolerance=Decimal("1e-55")):
    with localcontext() as context:
        context.prec = 90
        assert abs(actual - expected) <= tolerance, (actual, expected)


def test_flat_rsi_is_undefined_but_macd_zero_and_degenerate_bands_remain_distinct():
    result = frame([100] * 40)
    assert result.status == "ready"
    assert result.current.rsi.status == "flat_undefined" and result.current.rsi.value is None
    assert result.current.macd.status == "ready"
    assert (
        result.current.macd.line == result.current.macd.signal == result.current.macd.histogram == 0
    )
    boll = result.current.bollinger
    assert boll.status == "degenerate_band"
    assert boll.middle == boll.upper == boll.lower == 100 and boll.bandwidth == 0
    assert boll.percent_b is None
    assert result.previous.closed_bars == 39


def test_long_flat_series_keeps_zero_values_defined_without_exponent_drift():
    result = frame(["100.00000000"] * 1000)
    assert result.status == "ready"
    assert result.current.macd.histogram == 0
    assert result.current.rsi.status == "flat_undefined"
    assert result.current.bollinger.status == "degenerate_band"
    assert result.current.model_dump(mode="json")["macd"]["histogram"] == "0"


@pytest.mark.parametrize("count", [1, 2, 14, 15, 19, 20, 33, 34, 35])
def test_explicit_period_counts_and_previous_samples(count):
    result = frame([100] * count)
    assert result.current.closed_bars == count
    for value, minimum in (
        (result.current.rsi, 15),
        (result.current.macd, 34),
        (result.current.bollinger, 20),
    ):
        assert (value.status == "insufficient_history") == (count < minimum)
    assert (result.previous is not None) == (count > 1)
    if result.previous:
        assert result.current.event_time_ms - result.previous.event_time_ms == 14_400_000


def test_monotone_rsi_endpoints_and_symmetric_momentum_use_no_float():
    assert frame([100 + i for i in range(40)]).current.rsi.value == 100
    assert frame([100 - i for i in range(40)]).current.rsi.value == 0
    values = [100 + (i % 7) ** 2 for i in range(50)]
    mirrored = [300 - value for value in values]
    up, down = frame(values).current, frame(mirrored).current
    with localcontext() as context:
        context.prec = 90
        close_enough(up.rsi.value + down.rsi.value, Decimal(100))
        close_enough(up.macd.line, -down.macd.line)
        close_enough(up.macd.signal, -down.macd.signal)
        close_enough(up.macd.histogram, -down.macd.histogram)


def test_macd_and_wilder_rsi_match_independent_exact_rational_oracles():
    values = [100 + (i % 7) ** 2 for i in range(50)]
    fast = slow = Fraction(values[0])
    signal = Fraction(0)
    for value in values:
        fast = Fraction(11, 13) * fast + Fraction(2, 13) * value
        slow = Fraction(25, 27) * slow + Fraction(2, 27) * value
        line = fast - slow
        signal = Fraction(4, 5) * signal + Fraction(1, 5) * line
    point = frame(values).current
    close_enough(point.macd.line, decimal_fraction(line))
    close_enough(point.macd.signal, decimal_fraction(signal))
    close_enough(point.macd.histogram, decimal_fraction(line - signal))
    deltas = [Fraction(b - a) for a, b in zip(values, values[1:], strict=False)]
    gain = sum(max(d, Fraction(0)) for d in deltas[:14]) / 14
    loss = sum(max(-d, Fraction(0)) for d in deltas[:14]) / 14
    for delta in deltas[14:]:
        gain = Fraction(13, 14) * gain + max(delta, Fraction(0)) / 14
        loss = Fraction(13, 14) * loss + max(-delta, Fraction(0)) / 14
    close_enough(point.rsi.value, decimal_fraction(100 * gain / (gain + loss)))


def test_bollinger_uses_population_variance_decimal_sqrt_and_does_not_clamp_negative_band():
    result = frame(range(1, 21))
    with localcontext() as context:
        context.prec = 90
        deviation = Decimal("33.25").sqrt()
        upper, lower = Decimal("10.5") + 2 * deviation, Decimal("10.5") - 2 * deviation
        boll = result.current.bollinger
        assert boll.middle == Decimal("10.5") and boll.lower < 0
        close_enough(boll.upper, upper)
        close_enough(boll.lower, lower)
        close_enough(boll.bandwidth, (upper - lower) / Decimal("10.5"))
        close_enough(boll.percent_b, (20 - lower) / (upper - lower))
    assert result.previous.bollinger.status == "insufficient_history"


def test_retained_previous_sample_does_not_see_the_new_candle():
    values = [100 + (i % 7) ** 2 for i in range(45)]
    earlier, later = frame(values), frame([*values, 10000])
    assert earlier.current == later.previous
    assert earlier.snapshot_id != later.snapshot_id


@pytest.mark.parametrize("scale", [Decimal("0.00001"), Decimal("100000")])
def test_dimensionless_values_are_invariant_to_price_scale(scale):
    values = [Decimal(100 + (i % 7) ** 2) for i in range(45)]
    original, scaled = frame(values).current, frame([v * scale for v in values]).current
    close_enough(original.rsi.value, scaled.rsi.value)
    close_enough(original.bollinger.bandwidth, scaled.bollinger.bandwidth)
    close_enough(original.bollinger.percent_b, scaled.bollinger.percent_b)
    with localcontext() as context:
        context.prec = 90
        close_enough(
            original.macd.histogram * scale, scaled.macd.histogram, tolerance=Decimal("1e-50")
        )


def test_projection_is_independent_of_global_decimal_precision_and_rounding():
    snapshot, history = projection([100 + (i % 7) ** 2 for i in range(45)])
    expected = momentum_frame(snapshot, history)
    with localcontext() as context:
        context.prec, context.rounding = 6, ROUND_DOWN
        assert momentum_frame(snapshot, history) == expected


@pytest.mark.parametrize("value", ["1" * 65, "1e-65"])
def test_unsupported_numeric_precision_is_explicit_and_contains_no_false_zero(value):
    result = frame([value] * 40)
    assert result.status == "unsupported_precision"
    assert result.current is result.previous is None


def test_old_price_profile_and_gapped_history_do_not_generate_momentum():
    assert frame([100] * 40, formula="crypto-price-v1").status == "unsupported_profile"
    snapshot, history = projection([100] * 40)
    history = history.model_copy(update={"candles": history.candles[:10] + history.candles[11:]})
    analysis = ResearchPriceAnalysis.model_validate(
        analyze_history(history, now=history.received_at)
    )
    result = momentum_frame(snapshot.model_copy(update={"analysis": analysis}), history)
    assert result.status == "history_gapped" and result.current is None


@pytest.mark.parametrize("tamper", ["interior", "source", "market", "closed"])
def test_history_cannot_borrow_another_publication_identity(tamper):
    snapshot, history = projection([100 + i for i in range(40)])
    if tamper == "interior":
        rows = list(history.candles)
        rows[5] = rows[5].model_copy(update={"quote_volume": Decimal(999)})
        history = history.model_copy(update={"candles": tuple(rows)})
    elif tamper == "closed":
        history = history.model_copy(update={"candles": history.candles[:-1]})
    elif tamper == "source":
        history = history.model_copy(update={"source_url": "https://example.test/different"})
    else:
        history = history.model_copy(
            update={"series": history.series.model_copy(update={"asset": "ETH"})}
        )
    with pytest.raises(ValueError, match="research_momentum_history_"):
        momentum_frame(snapshot, history)


@pytest.mark.parametrize("tamper", ["float", "period", "time", "band", "clock"])
def test_dto_rejects_bad_values_maturity_clock_and_window(tamper):
    value = frame([100 + i for i in range(40)]).model_dump(mode="json")
    if tamper == "float":
        value["current"]["rsi"]["value"] = 50.0
    elif tamper == "period":
        value["current"]["macd"] = {"status": "insufficient_history"}
    elif tamper == "time":
        value["previous"]["event_time_ms"] -= 14_400_000
    elif tamper == "band":
        value["current"]["bollinger"]["upper"] = "1"
    else:
        value["source_available_at"] = "2020-01-01T00:00:00Z"
    with pytest.raises(ValidationError):
        ResearchMomentumFrame.model_validate(value)


def test_known_time_and_daily_scope_are_enforced_by_projection_bundle():
    four = frame([100] * 40)
    values = dict(as_of=four.source_published_at, four_hour=four, daily_status="not_requested")
    assert ResearchMomentumInputs(**values).daily is None
    values["as_of"] -= timedelta(seconds=2)
    with pytest.raises(ValidationError, match="input_not_known"):
        ResearchMomentumInputs(**values)
