"""Reference profile: exact conservation, scales, missingness and bounded work."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from types import SimpleNamespace

import pytest

from app.services.structure import ProfileScorer, ScoreBundle, ScoringConfig, StructureFusionEngine
from app.services.structure.profile_math import (
    MAX_PROFILE_BINS,
    _continuous_value_area,
    build_profile,
)


def candles(price_scale="1", volume_scale="1", n=20):
    with localcontext() as ctx:
        ctx.prec = 256
        price, volume = Decimal(price_scale), Decimal(volume_scale)
        return [
            SimpleNamespace(
                ts_open=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=4 * i),
                open=(Decimal(100) + i) * price,
                high=(Decimal(103) + i) * price,
                low=(Decimal(98) + i) * price,
                close=(Decimal(101) + i) * price,
                volume=(Decimal(i + 1) / 10) * volume,
            )
            for i in range(n)
        ]


@pytest.mark.parametrize("price", ["1e-100", "1e-24", "1e-6", "1", "1e6", "1e24", "1e100"])
@pytest.mark.parametrize("quantity", ["1e-100", "1e-12", "1", "1e12", "1e100"])
def test_same_trajectory_is_invariant_to_price_and_quantity_units(price, quantity):
    base = build_profile(candles(), timeframe="4h")
    result = build_profile(candles(price, quantity), timeframe="4h")
    assert base["availability"] == result["availability"] == "ready"
    for key in (
        "bucket_count",
        "poc_key",
        "value_area_first_key",
        "value_area_last_key",
        "event_key",
        "direction_score",
        "balance_score",
        "poc_shift",
    ):
        assert result[key] == base[key], key
    with localcontext() as ctx:
        ctx.prec = 256
        for key in ("poc", "val", "vah", "early_poc", "late_poc"):
            if base[key] is None:
                assert result[key] is None
                continue
            assert abs(Decimal(result[key]) / Decimal(price) - Decimal(base[key])) < Decimal(
                "1e-120"
            )
        assert Decimal(result["total_volume"]) == Decimal(base["total_volume"]) * Decimal(quantity)
    assert result["allocated_volume"] == result["total_volume"]
    assert Decimal("0.7") <= Decimal(result["value_area_coverage"]) <= 1
    assert 1 <= result["bucket_count"] <= MAX_PROFILE_BINS
    assert (
        Decimal(result["grid_min"])
        <= Decimal(result["val"])
        <= Decimal(result["poc"])
        <= Decimal(result["vah"])
        <= Decimal(result["grid_max"])
    )


def test_sparse_value_area_traverses_zero_bins_and_reaches_target():
    bins = {0: Fraction(50), 10: Fraction(50)}
    selected = _continuous_value_area(bins, 0, Fraction(70))
    assert selected == set(range(11))
    assert sum(bins.get(key, 0) for key in selected) == 100
    with pytest.raises(ValueError, match="unbounded"):
        _continuous_value_area({0: 1, MAX_PROFILE_BINS: 1}, 0, 2)


def test_quantity_totals_preserve_tiny_real_amounts_beside_large_ones():
    sample = candles()
    for row in sample:
        row.volume = Decimal("1e-128")
    sample[0].volume = Decimal("1e128")
    result = build_profile(sample)
    with localcontext() as ctx:
        ctx.prec = 512
        exact = sum((row.volume for row in sample), Decimal(0))
        assert Decimal(result["total_volume"]) == exact
        assert Decimal(result["allocated_volume"]) == exact


@pytest.mark.parametrize(
    "value,availability",
    [
        ("0", "no_volume"),
        ("-1", "invalid_input"),
        ("NaN", "invalid_input"),
        ("Infinity", "invalid_input"),
        (None, "invalid_input"),
        ("1e-200", "unsupported_precision"),
    ],
)
def test_bad_or_absent_volume_never_creates_a_market_fact(value, availability):
    sample = candles()
    for row in sample:
        row.volume = Decimal(value) if value is not None else None
    assert build_profile(sample)["availability"] == availability
    detected = ProfileScorer().detect("btc-usdt-perp", "4h", sample)
    assert detected.score.direction == "unavailable"
    assert detected.score.effective_score == detected.score.confidence == 0
    assert not detected.active_items and not detected.events and not detected.geometry


@pytest.mark.parametrize("size", [0, 1])
def test_insufficient_samples_keep_prices_unknown(size):
    result = build_profile(candles(n=size))
    assert result["availability"] == "insufficient_sample"
    assert all(result[key] is None for key in ("poc", "val", "vah"))


def test_flat_prices_and_broken_candle_do_not_form_value_area():
    sample = candles()
    for row in sample:
        row.open = row.high = row.low = row.close = Decimal("0.0000007")
    assert build_profile(sample)["availability"] == "degenerate_range"
    sample[0].high = Decimal("0.0000006")
    assert build_profile(sample)["availability"] == "invalid_input"


def test_poc_migration_uses_volume_distributions_not_mean_closes():
    sample = candles(n=8)
    for i, row in enumerate(sample):
        row.open = row.high = row.low = row.close = Decimal(2 if i % 2 == 0 else 18)
        row.volume = Decimal(100 if (i < 4) == (i % 2 == 0) else 1)
    # The two halves have exactly the same arithmetic mean close, different POCs.
    assert sum(c.close for c in sample[:4]) == sum(c.close for c in sample[4:])
    result = build_profile(sample, bucket_bps="0.000000000001")
    assert result["bucket_count"] == MAX_PROFILE_BINS
    assert Decimal(result["early_poc"]) < Decimal(result["late_poc"])
    assert result["poc_shift"] == 1
    assert result["value_area_first_key"] == 0
    assert result["value_area_last_key"] == MAX_PROFILE_BINS - 1
    assert result["value_area_coverage"] == "1"


def test_one_empty_half_does_not_claim_poc_is_unchanged():
    sample = candles()
    for row in sample[:10]:
        row.volume = Decimal(0)
    result = build_profile(sample)
    assert result["availability"] == "ready" and result["early_poc"] is None
    assert result["poc_shift"] is result["imbalance"] is None
    assert any("不可比" in reason for reason in result["reasons"])
    detected = ProfileScorer().detect("test", "4h", sample)
    assert "imbalance" not in detected.score.metadata
    assert detected.active_items[0].confirmation_ts is None
    assert detected.active_items[0].lifecycle_status == "observed"
    assert detected.events[0].status == "observed"
    assert all(
        isinstance(value, str) for value in detected.active_items[0].key_levels_json.values()
    )


def test_equal_volume_plateau_keeps_geometry_but_never_votes_for_direction():
    sample = candles()
    for row in sample:
        row.open, row.close, row.low, row.high = map(Decimal, (105, 109, 100, 110))
    result = build_profile(sample)
    assert result["availability"] == "ready" and result["poc_tie_count"] > 1
    assert result["direction_available"] is False
    assert result["poc_shift"] is None
    detected = ProfileScorer().detect("test", "4h", sample)
    assert detected.geometry and detected.active_items
    assert detected.score.direction == "unavailable" and detected.score.confidence == 0
    assert detected.score.metadata["direction_availability"] == "ambiguous_poc"
    assert "并列" in detected.score.top_reasons[0]


def test_missing_profile_has_no_weight_driver_or_balance_vote_and_does_not_mutate_input():
    unavailable = ProfileScorer().detect("test", "4h", []).score
    # A producer accidentally leaves nonzero numbers: availability still wins.
    unavailable.direction_score = unavailable.confidence = 1
    unavailable.evidence_count = 500
    bundles = {name: ScoreBundle(name, "neutral", 0, 0, 0, 0) for name in ("swing", "classic")}
    bundles["profile"] = unavailable
    original = deepcopy(bundles)
    result = StructureFusionEngine(ScoringConfig()).fuse("4h", bundles)
    assert result.regime == "unknown"
    assert result.weights["profile"] == result.contribution_breakdown["profile"] == 0
    assert result.evidence_density == 0 and result.overall_score == 0
    assert not any("样本不足" in text for text in result.primary_drivers)
    assert bundles == original
