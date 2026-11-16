"""Independent physical-window/Decimal oracles and source-identity counterexamples."""

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal, localcontext
from fractions import Fraction

import pytest
from pydantic import ValidationError

from app.schemas.research import ResearchCandle, ResearchHistory, ResearchSeries
from app.schemas.research_compression import ResearchCompressionFrame
from app.schemas.research_price import ResearchPriceAnalysis, ResearchPriceSnapshot
from app.services.research_compression import _rank_series, compression_frame, compression_frames
from app.services.research_price import analyze_history

START = datetime(2024, 1, 1, tzinfo=timezone.utc)
DAY = 86400000
D = Decimal


def case(values, *, timeframe="1d", product="SPOT", asset="BTC", volumes=None, spread="0"):
    series = ResearchSeries(asset=asset, product=product, timeframe=timeframe)
    start = int(START.timestamp()) * 1000
    rows = tuple(
        ResearchCandle(
            ts_open=start + i * series.duration_ms,
            open=str(v),
            close=str(v),
            high=D(str(v)) + D(spread) if D(spread) else D(str(v)),
            low=D(str(v)) - D(spread) if D(spread) else D(str(v)),
            volume=str(volumes[i]) if volumes is not None else "1",
            quote_volume=str(D(str(v)) * (D(str(volumes[i])) if volumes is not None else 1)),
            closed=True,
        )
        for i, v in enumerate(values)
    )
    history = ResearchHistory(
        series=series,
        candles=rows,
        source_url="https://www.okx.com/api/v5/market/history-candles",
        received_at=START + timedelta(milliseconds=len(rows) * series.duration_ms, seconds=1),
    )
    return bind(history), history


def bind(history):
    a = ResearchPriceAnalysis.model_validate(analyze_history(history, now=history.received_at))
    return ResearchPriceSnapshot(
        snapshot_id="research-price:" + hashlib.sha256(a.input_hash.encode()).hexdigest(),
        analysis=a,
        published_at=history.received_at,
        history_document="a" * 64,
    )


def frame(snapshot, history, **kwargs):
    return compression_frame(snapshot, history, as_of=snapshot.published_at, **kwargs)


def features(value):
    return {f.name: f for f in value.features}


def close_enough(value, expected):
    with localcontext() as ctx:
        ctx.prec = 90
        assert abs(value - expected) < D("1e-55"), (value, expected)


def test_independent_formula_oracles_and_explicit_native_horizons():
    snap, history = case([100 + i % 7 for i in range(50)], spread="2")
    result = frame(snap, history)
    f = features(result)
    rows = history.candles
    with localcontext() as ctx:
        ctx.prec = 90
        closes = [r.close for r in rows]
        returns = [(b / a).ln() for a, b in zip(closes[-15:-1], closes[-14:], strict=True)]
        close_enough(f["rv"].value, (sum((r * r for r in returns), D(0)) * 365 / 14).sqrt())
        mean = sum(closes[-20:]) / 20
        close_enough(
            f["bbw20"].value, 4 * (sum((v - mean) ** 2 for v in closes[-20:]) / 20).sqrt() / mean
        )
        tr = [
            max(
                Fraction(b.high - b.low),
                abs(Fraction(b.high - a.close)),
                abs(Fraction(b.low - a.close)),
            )
            for a, b in zip(rows, rows[1:], strict=False)
        ]
        atr = sum(tr[:14]) / 14
        for v in tr[14:]:
            atr = (13 * atr + v) / 14
        expected = atr / Fraction(closes[-1])
        close_enough(f["natr14"].value, D(expected.numerator) / D(expected.denominator))
        close_enough(
            f["mean_relative_tr"].value,
            D(sum(tr[-14:]).numerator) / D(sum(tr[-14:]).denominator) / 14 / closes[-15],
        )
        assert (
            f["range_width"].value
            == (max(r.high for r in rows[-14:]) - min(r.low for r in rows[-14:])) / rows[-15].close
        )
    assert f["natr14"].window_bars == 14 and f["bbw20"].window_bars == 20
    assert result.natr_seed_bars == 50 and result.before_window_close == rows[-15].close
    assert result.decision_use == "diagnostic_only_no_direction_or_permission_change"
    assert ResearchCompressionFrame.model_validate(result.model_dump(mode="json")) == result


@pytest.mark.parametrize("timeframe,n", [("1d", 14), ("4h", 84)])
@pytest.mark.parametrize("days", [7, 14, 28])
def test_physical_horizon_and_previous_close_are_exact(timeframe, n, days):
    n = n * days // 14
    s, h = case([100] * (n + 1), timeframe=timeframe)
    value = frame(s, h, window_days=days)
    assert value.required_bars == n
    assert value.end_close_ms - h.candles[1].ts_open == days * DAY
    assert features(value)["rv"].value == features(value)["mean_relative_tr"].value == 0
    short = frame(*case([100] * n, timeframe=timeframe), window_days=days)
    assert features(short)["rv"].status == "insufficient_window"
    assert features(short)["volume"].value == n
    assert short.before_window_close is None


def test_flat_closes_do_not_hide_wide_intrabar_tr_or_claim_extreme_tied_rank():
    value = frame(*case([100] * 410, spread="20"))
    f = features(value)
    assert f["rv"].value == f["bbw20"].value == 0
    assert f["range_width"].value == f["mean_relative_tr"].value == D("0.4")
    assert f["path_efficiency"].status == "zero_denominator"
    for name in ("range_width", "rv", "mean_relative_tr", "natr14", "bbw20"):
        assert f[name].reference.midrank == D("0.5") and f[name].low_run.bars == 0
        assert f[name].reference.ties == 365 and f[name].reference.status == "ready"


def test_independent_rolling_rank_excludes_current_and_old_points_with_exact_ties():
    values = [D(i % 17) for i in range(420)]
    start = int(START.timestamp()) * 1000
    ends = [start + (i + 1) * DAY for i in range(len(values))]
    ranks = _rank_series(values, ends, DAY)
    for i in (0, 1, 364, 365, 366, 419):
        actual, run = ranks[i]
        past = values[max(0, i - 365) : i]
        assert actual["actual"] == len(past)
        if past:
            below = sum(v < values[i] for v in past)
            ties = sum(v == values[i] for v in past)
            with localcontext() as ctx:
                ctx.prec = 64
                assert actual["midrank"] == (D(below) + D(ties) / 2) / len(past)
        if actual["status"] != "ready":
            assert run["bars"] == 0
    lows = [D(100)] * 365 + [D(1)] * 4
    rows = _rank_series(lows, ends[:369], DAY)
    assert rows[-1][1] == dict(bars=4, start_close_ms=ends[365], left_censored=True)


def test_partial_coverage_stays_partial_and_native_feature_maturity_is_independent():
    value = frame(*case([100] * 15))
    f = features(value)
    assert f["rv"].value == f["natr14"].value == 0
    assert f["bbw20"].status == "insufficient_window"
    assert f["rv"].reference.status == "no_reference"
    assert f["rv"].low_run.status == "reference_unavailable" and f["rv"].low_run.bars is None
    assert f["volume"].reference.status == "partial_reference"
    assert f["volume"].reference.actual == 1


def test_nonoverlapping_volume_uses_median_before_current_window_start_and_keeps_units():
    values = [100] * 392
    amounts = [1] * 378 + [3] * 14
    # One outlying old block must not turn the median into the arithmetic mean.
    amounts[14:28] = [1000] * 14
    for product, unit in [("SPOT", "BTC"), ("SWAP", "contracts")]:
        v = frame(*case(values, volumes=amounts, product=product))
        baseline = v.volume_baselines[0]
        assert baseline.actual_blocks == baseline.expected_blocks == 26
        assert baseline.median_total == 14 and baseline.current_total == 42 and baseline.ratio == 3
        assert baseline.unit == unit and v.volume_baselines[1].unit == "USDT"
        assert baseline.last_close_ms == v.end_close_ms - 14 * DAY
        assert baseline.first_open_ms == baseline.last_close_ms - 364 * DAY
    zero = frame(*case(values, volumes=[0] * 392))
    assert (
        zero.volume_baselines[0].status == "zero_baseline"
        and zero.volume_baselines[0].ratio is None
    )


def test_nominal_quote_volume_growth_is_not_base_quantity_growth():
    value = frame(*case([100] * 378 + [200] * 14, volumes=[1] * 392))
    assert value.volume_baselines[0].ratio == 1
    assert value.volume_baselines[1].ratio == 2


def test_aligned_projection_is_prefix_causal_without_relabelling_knowledge_clock():
    a, h = case([100 + i % 4 for i in range(2500)], timeframe="4h")
    earlier = a.analysis.event_time_ms - 12 * a.analysis.series.duration_ms
    native, aligned = compression_frames(
        a, h, as_of=a.published_at, end_close_ms=(a.analysis.event_time_ms, earlier)
    )
    h2 = h.model_copy(update={"candles": h.candles[:-12]})
    a2 = bind(h2)
    independent = frame(a2, h2)
    assert (
        aligned.features == independent.features
        and aligned.volume_baselines == independent.volume_baselines
    )
    assert aligned.end_close_ms == independent.end_close_ms < native.end_close_ms
    assert (
        aligned.source_close_ms == native.source_close_ms
        and aligned.snapshot_id == native.snapshot_id
    )
    assert aligned.knowledge_basis == "archive_derived_current_and_prefix_reference"
    assert features(aligned)["rv"].reference.actual == 2190


def test_bad_or_missing_interior_rows_are_not_spliced_into_returns():
    s, h = case([100 + i % 5 for i in range(100)])
    missing = h.model_copy(update={"candles": h.candles[:90] + h.candles[91:]})
    with pytest.raises(ValueError, match="segment_invalid"):
        frame(s, missing)
    # A legitimate producer restarts at the final continuous segment: only
    # nine bars remain, so old pre-gap history cannot repair the current window.
    new = frame(bind(missing), missing)
    assert new.source_had_gaps and new.actual_bars == 9
    assert features(new)["rv"].status == "insufficient_window"
    bad = h.model_copy(
        update={"candles": h.candles[:-1] + (h.candles[-1].model_copy(update={"closed": False}),)}
    )
    with pytest.raises(ValueError, match="segment_invalid"):
        frame(s, bad)


@pytest.mark.parametrize(
    "fault", ["ohlc", "volume", "source", "received", "market", "profile", "known"]
)
def test_root_binding_rejects_tampered_values_and_clocks(fault):
    s, h = case([100] * 100)
    at = s.published_at
    if fault in ("ohlc", "volume"):
        row = h.candles[10].model_copy(update={"high" if fault == "ohlc" else "volume": D("101")})
        h = h.model_copy(update={"candles": h.candles[:10] + (row,) + h.candles[11:]})
    elif fault == "source":
        h = h.model_copy(update={"source_url": "https://example.org"})
    elif fault == "received":
        h = h.model_copy(update={"received_at": h.received_at - timedelta(seconds=1)})
    elif fault == "market":
        h = h.model_copy(update={"series": h.series.model_copy(update={"product": "SWAP"})})
    elif fault == "profile":
        s = s.model_copy(
            update={
                "analysis": s.analysis.model_copy(update={"formula_version": "crypto-price-v1"})
            }
        )
    else:
        s = s.model_copy(update={"published_at": s.published_at + timedelta(seconds=1)})
    with pytest.raises(ValueError):
        compression_frame(s, h, as_of=at)


def test_future_and_older_noncanonical_rows_cannot_change_feature_values():
    s, h = case([100] * 400)
    later = h.candles[-1].model_copy(
        update={"ts_open": h.candles[-1].ts_open + DAY, "close": D("1000"), "high": D("1000")}
    )
    assert frame(s, h) == frame(s, h.model_copy(update={"candles": h.candles + (later,)}))


def test_decimal_context_scale_and_strict_input_limits():
    s, h = case([100 + i % 3 for i in range(100)])
    expected = frame(s, h)
    with localcontext() as ctx:
        ctx.prec = 12
        ctx.rounding = ROUND_DOWN
        assert frame(s, h) == expected
    scaled = frame(*case([D(v) / 1000000 for v in [100 + i % 3 for i in range(100)]]))
    for name in ("range_width", "rv", "mean_relative_tr", "natr14", "bbw20", "path_efficiency"):
        close_enough(features(expected)[name].value, features(scaled)[name].value)
    for days in (True, 14.0, 0, 21, 365):
        with pytest.raises(ValueError, match="window_invalid"):
            frame(s, h, window_days=days)
    with pytest.raises(ValueError, match="precision_unsupported"):
        frame(*case(["1." + "1234567890" * 7] * 100))
    with pytest.raises(ValidationError):
        case([100] * 20, volumes=[-1] * 20)
    with pytest.raises(ValidationError):
        ResearchCandle(
            ts_open=0,
            open=1.5,
            high="2",
            low="1",
            close="1",
            volume="1",
            quote_volume="1",
            closed=True,
        )


@pytest.mark.parametrize(
    "fault",
    [
        "rank",
        "coverage",
        "clock",
        "ratio",
        "direction",
        "unit",
        "native_window",
        "seed",
        "extent",
        "volume_clock",
    ],
)
def test_typed_contract_rejects_fake_ranks_ratios_and_permission_fields(fault):
    value = frame(*case([100] * 410)).model_dump(mode="json")
    if fault == "rank":
        value["features"][0]["reference"]["midrank"] = "0.99"
    elif fault == "coverage":
        value["features"][0]["reference"]["actual"] = 364
    elif fault == "clock":
        value["features"][0]["reference"]["last_close_ms"] = value["end_close_ms"]
    elif fault == "ratio":
        value["volume_baselines"][0]["ratio"] = "2"
    elif fault == "unit":
        value["features"][-2]["unit"] = "USDT"
    elif fault == "native_window":
        value["features"][3]["window_bars"] = 84
    elif fault == "seed":
        value["natr_seed_weight"] = None
    elif fault == "extent":
        value["volume_baselines"][0]["first_open_ms"] += DAY
    elif fault == "volume_clock":
        value["volume_baselines"][0]["last_close_ms"] += DAY
    else:
        value["direction"] = "BULLISH"
    with pytest.raises(ValidationError):
        ResearchCompressionFrame.model_validate(value)
