"""Closed, nested swings compete against a local channel on the structure page."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.structure.classic import ClassicScorer, detect_classic_patterns
from app.services.structure.common import Pivot


def observed(levels, *, volume="declining", scale=1):
    # Internal 109->104 and 110->107 legs make the last four local highs/lows
    # a poor representation of the outer envelope.
    turns = [
        (8, "low"),
        (10, "high"),
        (13, "low"),
        (21, "high"),
        (33, "low"),
        (36, "high"),
        (39, "low"),
        (46, "high"),
        (58, "low"),
    ]
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    values = dict(zip([i for i, _ in turns], levels, strict=True))
    knots = [(0, 100), *values.items(), (62, 103)]
    rows = []
    for i in range(63):
        a, b = next((a, b) for a, b in zip(knots, knots[1:], strict=False) if a[0] <= i <= b[0])
        price = (Decimal(a[1]) + Decimal(i - a[0]) * (b[1] - a[1]) / (b[0] - a[0])) * scale
        amount = Decimal(500 - 6 * i if volume == "declining" else 100 if volume == "flat" else 0)
        if volume == "missing":
            amount = None
        if volume == "invalid":
            amount = Decimal("NaN")
        rows.append(
            SimpleNamespace(
                ts_open=t0 + i * timedelta(hours=4),
                open=price,
                low=price,
                high=price,
                close=price,
                volume=amount,
                source="fixture",
                instrument_id="example",
                timeframe="4h",
            )
        )
    pivots = [
        Pivot(ts=rows[i].ts_open, index=i, price=float(rows[i].close), kind=kind)
        for i, kind in turns
    ]
    return rows, pivots


NESTED = [87, 105, 98, 119, 93, 110, 104, 113, 97]


def primary(rows, pivots):
    scored = ClassicScorer().detect("example", "4h", rows, pivots)
    return scored.score.metadata.get("classic_patterns", {}).get("primary") or {}


@pytest.mark.parametrize("scale", [1, 100])
@pytest.mark.parametrize(
    "volume,state",
    [
        ("declining", "contracting"),
        ("flat", "not_contracting"),
        ("zero", "not_contracting"),
        ("invalid", "unavailable"),
        ("missing", "unavailable"),
    ],
)
def test_contraction_price_volume_and_same_observed_geometry(scale, volume, state):
    rows, pivots = observed(NESTED, volume=volume, scale=scale)
    result = primary(rows, pivots)
    assert result["pattern_type"] == "symmetrical_triangle" and result["status"] == "forming"
    assert result["direction_bias"] == "neutral"
    evidence = result["contraction"]
    assert evidence["volume_state"] == state
    assert [p["index"] for p in evidence["anchors"]] == [8, 21, 33, 46, 58]
    assert [p["kind"] for p in evidence["anchors"]] == ["low", "high", "low", "high", "low"]
    assert list(map(Decimal, evidence["leg_ranges_pct"])) == [
        Decimal(f"{100 * delta / top:.4f}")
        for delta, top in [(32, 119), (26, 119), (20, 113), (16, 113)]
    ]
    assert Decimal(evidence["width_ratio"]) < Decimal(".75")
    upper, lower = [
        next(line["points"] for line in result["lines"] if line["role"] == role)
        for role in ("upper_boundary", "lower_boundary")
    ]
    polygon = result["region"]["polygon_points"]
    assert polygon == [upper[0], upper[-1], lower[-1], lower[0]]
    assert (
        Decimal(upper[0]["price"])
        > Decimal(upper[-1]["price"])
        > Decimal(lower[-1]["price"])
        > Decimal(lower[0]["price"])
    )
    assert not any(c.get("contraction") for c in detect_classic_patterns(rows, pivots))


@pytest.mark.parametrize(
    "damage", ["parallel", "expanded", "crossed", "reentry", "gap", "source", "dual"]
)
def test_do_not_call_range_breakout_or_discontinuous_history_a_forming_contraction(damage):
    levels = NESTED.copy()
    if damage == "parallel":
        levels[3] = levels[7] = 116
        levels[0] = levels[4] = levels[8] = 93
    if damage == "expanded":
        levels[8] = 85
    rows, pivots = observed(levels)
    if damage == "crossed":
        rows[-1].close = rows[-1].high = Decimal(125)
    if damage == "reentry":
        rows[-2].close = rows[-2].high = Decimal(125)
    if damage == "dual":
        pivots.insert(
            -1, Pivot(ts=rows[58].ts_open, index=58, price=float(rows[58].high), kind="high")
        )
    if damage == "gap":
        rows[-10].ts_open += timedelta(hours=1)
    if damage == "source":
        rows[-10].source = "other-market"
    assert not primary(rows, pivots).get("contraction")


def test_same_turns_keep_identity_as_chart_window_rolls_and_other_instruments_are_isolated():
    rows, pivots = observed(NESTED)
    result = primary(rows, pivots)
    shifted = primary(rows[1:], [replace(p, index=p.index - 1) for p in pivots])
    assert result["id"] == shifted["id"]
    wrong_scope = ClassicScorer().detect("other", "4h", rows, pivots)
    patterns = wrong_scope.score.metadata.get("classic_patterns") or {}
    assert not (patterns.get("primary") or {}).get("contraction")
    for row in rows:
        row.instrument_id = "other"
    other = (
        ClassicScorer()
        .detect("other", "4h", rows, pivots)
        .score.metadata["classic_patterns"]["primary"]
    )
    assert other["id"] != result["id"]


async def test_fresh_ttl_does_not_mask_a_pre_contraction_publication(monkeypatch):
    from test_classic_geometry_contract import candle_reads

    from app.services.structure.snapshot_service import (
        REFERENCE_DETECTOR_VERSION,
        StructureSnapshotService,
    )

    rows = candle_reads("rectangle_range")
    service = StructureSnapshotService(None)
    old = service._build_bundle_from_candles(
        rows[0].instrument_id, "4h", rows, include_geometry=True, cache_state="fresh"
    )
    wire = old.model_dump(mode="json")
    wire["snapshot"]["detector_version"] = REFERENCE_DETECTOR_VERSION.split(":vcp-")[0]
    cache = SimpleNamespace(payload_json=wire, snapshot_at=old.snapshot.generated_at)
    monkeypatch.setattr(service, "_load_candles", AsyncMock(return_value=rows))
    monkeypatch.setattr(service, "_get_cached_bundle", AsyncMock(return_value=cache))
    monkeypatch.setattr("app.services.structure.snapshot_service.cache_status", lambda _: "fresh")
    result = await service.get_bundle(rows[0].instrument_id, "4h")
    assert result.is_stale and result.cache_state == "stale"
    assert result.snapshot.snapshot_version == old.snapshot.snapshot_version
    assert result.snapshot.detector_version == wire["snapshot"]["detector_version"]
