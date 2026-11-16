"""Analytical line fixtures protect price-scale, shape and published geometry."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.schemas.market import CandleRead
from app.services.structure.classic import (
    ClassicScorer,
    _classic_quality_gate,
    build_classic_patterns_payload,
    detect_channels,
    detect_rectangles,
    detect_triangles,
    detect_wedges,
)
from app.services.structure.common import Pivot


def shape(kind, scale="1", *, length=100, slope="0.1", hours=4):
    scale, slope = Decimal(scale), Decimal(slope)

    def bounds(index):
        x = Decimal(index)
        if kind == "ascending_triangle":
            return Decimal(110), Decimal(96) + x / 10
        if kind == "descending_triangle":
            return Decimal(114) - x / 10, Decimal(100)
        if kind == "symmetrical_triangle":
            return Decimal(115) - x / 20, Decimal(95) + x / 20
        if kind == "rising_wedge":
            return Decimal(110) + x / 20, Decimal(95) + x * Decimal("0.12")
        if kind == "falling_wedge":
            return Decimal(115) - x * Decimal("0.12"), Decimal(100) - x / 20
        if kind == "channel":
            return Decimal(110) + x * slope, Decimal(100) + x * slope
        return Decimal(110), Decimal(100)

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    candles, pivots = [], []
    for index in range(length):
        upper, lower = bounds(index)
        # A deterministic triangular wave touches each analytic boundary.
        weight = Decimal(index % 20) / 10
        if weight > 1:
            weight = 2 - weight
        close = (lower + (upper - lower) * weight) * scale
        candles.append(
            SimpleNamespace(
                ts_open=start + timedelta(hours=hours * index),
                open=close,
                high=min(upper * scale, close + scale / 100),
                low=max(lower * scale, close - scale / 100),
                close=close,
                volume=Decimal(100),
            )
        )
        if 10 <= index <= length - 10 and index % 10 == 0:
            side = "high" if index % 20 == 10 else "low"
            price = (upper if side == "high" else lower) * scale
            pivots.append(Pivot(candles[-1].ts_open, float(price), side, index))
    highs = [p for p in pivots if p.kind == "high"]
    lows = [p for p in pivots if p.kind == "low"]
    return candles, pivots, highs, lows


def candle_reads(kind, scale="1", *, length=100, timeframe="4h"):
    candles, _, _, _ = shape(kind, scale, length=length, hours=24 if timeframe == "1d" else 4)
    return [
        CandleRead(
            candle_id=i,
            instrument_id="hype-usdt-perp",
            timeframe=timeframe,
            source="analytic-fixture",
            **vars(candle),
        )
        for i, candle in enumerate(candles)
    ]


@pytest.mark.parametrize("scale", ["0.000001", "1", "1000"])
@pytest.mark.parametrize(
    "kind,detector",
    [
        ("rectangle_range", detect_rectangles),
        ("ascending_triangle", detect_triangles),
        ("descending_triangle", detect_triangles),
        ("symmetrical_triangle", detect_triangles),
        ("rising_wedge", detect_wedges),
        ("falling_wedge", detect_wedges),
        ("channel", detect_channels),
    ],
)
def test_analytic_shape_has_the_same_type_at_every_price_scale(kind, detector, scale):
    candles, _, highs, lows = shape(kind, scale)
    candidates = detector(candles, highs, lows)
    assert kind in {c["pattern_type"] for c in candidates}


def test_a_sloping_parallel_band_is_not_a_horizontal_box():
    candles, _, highs, lows = shape("channel")
    assert detect_channels(candles, highs, lows)
    assert detect_rectangles(candles, highs, lows) == []


def test_clean_long_rising_channel_is_not_rejected_for_total_height_or_window_share():
    candles, _, highs, lows = shape("channel", length=180, slope="0.5")
    candidate = detect_channels(candles, highs, lows)[0]
    gate = _classic_quality_gate(candles, candidate)
    assert gate["renderable"], gate["hidden_reason"]
    assert gate["checks"]["channel"]["containment_ratio"] == 1


def test_render_quality_check_does_not_mutate_market_direction_or_phase():
    candles, _, highs, lows = shape("channel")
    candidate = detect_channels(candles, highs, lows)[0]
    candles[-1].close += 100
    before = deepcopy(candidate)
    _classic_quality_gate(candles, candidate)
    assert candidate == before


def test_published_region_and_boundary_share_an_observed_endpoint_and_keep_small_prices():
    candles, pivots, highs, lows = shape("rectangle_range", "0.000001")
    candidates = detect_rectangles(candles, highs, lows)
    assert candidates
    payload = build_classic_patterns_payload("fixture", "4h", candles, candidates)
    primary = payload["primary"]
    assert primary is not None
    assert payload["version"] == "classic-pattern-region-v2"
    region = primary["region"]["polygon_points"]
    upper = next(line for line in primary["lines"] if line["role"] == "upper_boundary")
    lower = next(line for line in primary["lines"] if line["role"] == "lower_boundary")
    assert {line["role"] for line in primary["lines"]} == {"upper_boundary", "lower_boundary"}
    assert region[0] == upper["points"][0] and region[3] == lower["points"][0]
    assert region[1]["index"] == region[2]["index"] == upper["points"][-1]["index"]
    assert region[1]["price"] == upper["points"][-1]["price"]
    assert region[2]["price"] == lower["points"][-1]["price"]
    assert region[1]["index"] == len(candles) - 1
    assert Decimal(region[0]["price"]) == Decimal("0.00011")
    assert all(isinstance(point["price"], str) for point in region)
    scored = ClassicScorer().detect("fixture", "4h", candles, pivots)
    assert all(isinstance(p["price"], str) for g in scored.geometry for p in g.points_json)


def test_adaptive_pivots_keep_the_same_anchors_when_the_price_unit_changes():
    from app.services.structure.pivots import detect_pivots_adaptive

    expected = [(p.index, p.kind) for p in detect_pivots_adaptive(candle_reads("channel"), "4h")]
    assert expected
    for scale in ("0.000000001", "0.000001", "1000"):
        actual = detect_pivots_adaptive(candle_reads("channel", scale), "4h")
        assert [(p.index, p.kind) for p in actual] == expected


def test_small_price_boundary_caption_keeps_distinct_prices():
    from app.services.structure.text_logic import resolve_structure_text

    result = resolve_structure_text(
        local_state="inside",
        boundary_valid=True,
        lower_boundary=0.0001,
        upper_boundary=0.00011,
    )
    assert "0.00011000" in result["headline"] and "0.00010000" in result["headline"]


@pytest.mark.parametrize("side,bias", [(1, "bullish"), (-1, "bearish")])
def test_channel_closed_break_has_consistent_phase_bias_and_first_observed_endpoint(side, bias):
    candles, _, highs, lows = shape("channel")
    for candle in candles[93:]:
        for key in ("open", "high", "low", "close"):
            setattr(candle, key, getattr(candle, key) + side * 15)
    candidate = detect_channels(candles, highs, lows)[0]
    assert candidate["status"] == "confirmed" and candidate["bias"] == bias
    assert candidate["direction_score"] * side > 0
    payload = build_classic_patterns_payload("fixture", "4h", candles, [candidate])
    primary = payload["primary"]
    assert primary is not None
    assert primary["status"] == ("breakout_confirmed" if side == 1 else "breakdown_confirmed")
    assert primary["display_range"]["projection_end_index"] == 93
    assert primary["region"]["polygon_points"][1]["index"] == 93
    upper = next(line for line in primary["lines"] if line["role"] == "upper_boundary")
    assert primary["levels"]["resistance_line"] == upper["points"][-1]["price"]


def test_crossed_boundary_lines_are_hidden_even_with_high_render_scores():
    candles, _, highs, lows = shape("channel")
    candidate = detect_channels(candles, highs, lows)[0]
    for geometry in candidate["geometry"]:
        if geometry.get("meta_json", {}).get("role") == "lower_boundary":
            for point in geometry["points"]:
                point["price"] += 50
    gate = _classic_quality_gate(candles, candidate)
    assert gate["renderable"] is False
    assert "边界交叉" in gate["hidden_reason"]


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("missing_rows", [False, True])
async def test_detector_upgrade_preserves_published_snapshot_and_marks_old_rules_stale(
    old, missing_rows, monkeypatch
):
    from app.services.structure import snapshot_service
    from app.services.structure.snapshot_service import (
        REFERENCE_DETECTOR_VERSION,
        StructureSnapshotService,
    )

    candles = candle_reads("rectangle_range")
    service = StructureSnapshotService(None)
    bundle = service._build_bundle_from_candles(
        "hype-usdt-perp", "4h", candles, cache_state="fresh", include_geometry=True
    )
    bundle.snapshot.detector_version = "structure-v8-stable" if old else REFERENCE_DETECTOR_VERSION
    frozen = bundle.snapshot.model_dump(mode="json")
    monkeypatch.setattr(snapshot_service, "cache_status", lambda _: "fresh")
    service._load_candles = AsyncMock(return_value=[] if missing_rows else candles)
    service._get_cached_bundle = AsyncMock(
        return_value=SimpleNamespace(payload_json=bundle.model_dump(mode="json"))
    )
    result = await service.get_bundle("hype-usdt-perp", "4h")
    assert result.snapshot.model_dump(mode="json") == frozen
    assert result.is_stale is old
    if old:
        assert result.cache_state == "stale" and "保留上次图表" in result.status_message
