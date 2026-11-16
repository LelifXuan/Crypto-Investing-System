"""A fitted price and its candle index must refer to the same instant."""

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_classic_geometry_contract import shape

from app.schemas.research import ResearchHistory
from app.services.structure.classic import (
    build_classic_patterns_payload,
    detect_channels,
    detect_classic_patterns,
    detect_triangles,
    detect_wedges,
)
from app.services.structure.pivots import detect_pivots_adaptive


@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
@pytest.mark.parametrize(
    "kind,base,slope",
    [
        ("ascending_triangle", "96", "0.1"),
        ("descending_triangle", "100", "0"),
        ("symmetrical_triangle", "95", "0.05"),
        ("rising_wedge", "95", "0.12"),
        ("falling_wedge", "100", "-0.05"),
    ],
)
def test_lower_boundary_uses_its_own_time_on_known_analytic_line(kind, base, slope, scale):
    candles, _, highs, lows = shape(kind, scale)
    method = detect_triangles if "triangle" in kind else detect_wedges
    candidate = next(c for c in method(candles, highs, lows) if c["pattern_type"] == kind)
    line = next(g for g in candidate["geometry"] if g["kind"] == "lower_boundary")
    for point in line["points"]:
        expected = (Decimal(base) + Decimal(slope) * point["index"]) * Decimal(scale)
        assert abs(Decimal(str(point["price"])) - expected) <= abs(expected) * Decimal("1e-12")
        assert datetime.fromisoformat(point["ts"]) == candles[point["index"]].ts_open


def test_real_daily_phase_agrees_with_the_same_observed_boundary():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/classic-boundary-clock-v1.json").read_text(
            encoding="utf-8"
        )
    )
    history = ResearchHistory.model_validate(fixture["history"])
    candles = [
        SimpleNamespace(
            ts_open=datetime.fromtimestamp(b.ts_open / 1000, timezone.utc),
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
        )
        for b in history.candles
    ]
    pivots = detect_pivots_adaptive(candles, timeframe="1d")
    candidates = detect_classic_patterns(candles, pivots, max_candidates=4)
    payload = build_classic_patterns_payload(history.series.key, "1d", candles, candidates)
    primary = payload["primary"]
    assert primary is not None and primary["source_pattern_type"] == "rising_wedge"
    assert primary["status"] == "breakdown_confirmed"
    line = next(p for p in primary["lines"] if p["role"] == "lower_boundary")
    end = line["points"][-1]
    assert candles[end["index"]].close < Decimal(end["price"])


@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
@pytest.mark.parametrize(
    "kind",
    [
        "ascending_triangle",
        "descending_triangle",
        "symmetrical_triangle",
        "rising_wedge",
        "falling_wedge",
    ],
)
def test_converging_shapes_are_not_parallel_channels(kind, scale):
    candles, _, highs, lows = shape(kind, scale)
    assert not detect_channels(candles, highs, lows)


@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
def test_parallel_channel_remains_valid_during_greedy_history_expansion(scale):
    candles, _, highs, lows = shape("channel", scale, length=180)
    channels = detect_channels(candles, highs, lows)
    assert channels and channels[0]["pattern_type"] == "channel"
    assert min(p.index for p in channels[0]["points"]) <= 20
