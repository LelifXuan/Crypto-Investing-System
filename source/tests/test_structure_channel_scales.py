"""Actual cropped public case: triangle break and separate descending channels."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_classic_geometry_contract import shape

from app.services.structure.classic import (
    ClassicScorer,
    _channel_containment_check,
    _classic_quality_gate,
    build_classic_patterns_payload,
    detect_channels,
    detect_classic_patterns,
)
from app.services.structure.pivots import detect_pivots_adaptive

FIXTURE = Path(__file__).parent / "fixtures/structure/btc_triangle_channels_20261024.json"


def actual_candles(scale=Decimal(1)):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [
        SimpleNamespace(
            ts_open=datetime.fromisoformat(row[0]).replace(tzinfo=UTC),
            **{
                key: Decimal(row[index + 1]) * scale
                for index, key in enumerate(("open", "high", "low", "close", "volume"))
            },
        )
        for row in payload["candles"]
    ]


@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
def test_actual_triangle_break_keeps_two_distinct_valid_channel_scales(scale):
    candles = actual_candles(Decimal(scale))
    pivots = detect_pivots_adaptive(candles, "1d")
    candidates = detect_classic_patterns(candles, pivots)
    contract = build_classic_patterns_payload("btc-usdt-perp", "1d", candles, candidates)
    assert contract["primary"]["pattern_type"] == "symmetrical_triangle"
    assert contract["primary"]["status"] == "breakdown_confirmed"
    channels = [item for item in contract["candidates"] if item["pattern_type"] == "channel"]
    assert len(channels) == 2
    assert {item["channel_scale"] for item in channels} == {"broad", "local"}
    assert all(item["renderable"] and item["context_visible"] for item in channels)
    for candidate in (item for item in candidates if item["pattern_type"] == "channel"):
        assert candidate["levels"]["upper_slope"] < 0 and candidate["levels"]["lower_slope"] < 0
        assert _classic_quality_gate(candles, candidate)["renderable"]
        assert _channel_containment_check(candles, candidate)["latest_position"] == "inside"
        assert min(point.ts for point in candidate["points"]) >= datetime(2026, 9, 21, tzinfo=UTC)
    assert all(
        item["display_range"]["projection_end_index"] <= len(candles) - 1 for item in channels
    )


def test_parallel_fit_windows_do_not_make_duplicate_channels():
    candles, _, highs, lows = shape("channel", length=180, slope="-0.1")
    channels = detect_channels(candles, highs, lows)
    assert len(channels) == 1
    assert min(point.index for point in channels[0]["points"]) <= 20


def test_archived_v11_research_fit_does_not_silently_adopt_new_channels():
    candles = actual_candles()
    pivots = detect_pivots_adaptive(candles, "1d")
    legacy = detect_classic_patterns(candles, pivots, multiscale_channels=False)
    current = detect_classic_patterns(candles, pivots)
    assert not any(item["pattern_type"] == "channel" for item in legacy)
    assert sum(item["pattern_type"] == "channel" for item in current) == 2
    assert legacy[0]["pattern_type"] == current[0]["pattern_type"] == "symmetrical_triangle"


def test_two_channels_do_not_multiply_classic_direction_votes():
    candles = actual_candles()
    pivots = detect_pivots_adaptive(candles, "1d")
    candidates = detect_classic_patterns(candles, pivots)
    detected = ClassicScorer().detect("btc-usdt-perp", "1d", candles, pivots)
    assert len([item for item in candidates if item["pattern_type"] == "channel"]) == 2
    assert detected.score.direction_score == candidates[0]["direction_score"]
    assert detected.score.direction == candidates[0]["bias"]


def test_wick_recovery_does_not_invalidate_a_channel_but_own_close_does():
    candles = actual_candles()
    pivots = detect_pivots_adaptive(candles, "1d")
    channels = detect_channels(
        candles, [p for p in pivots if p.kind == "high"], [p for p in pivots if p.kind == "low"]
    )
    changed = deepcopy(candles)
    changed[-1].low = Decimal("70000")
    for channel in channels:
        assert _channel_containment_check(changed, channel)["latest_position"] == "inside"
    changed[-1].close = Decimal("70000")
    for channel in channels:
        assert _channel_containment_check(changed, channel)["latest_position"] == "below"
