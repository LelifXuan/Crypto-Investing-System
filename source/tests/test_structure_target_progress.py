from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_classic_geometry_contract import candle_reads, shape

from app.schemas.market import CandleRead
from app.schemas.structure import StructureRetiredPatternRead, StructureTargetProgressRead
from app.services.structure.classic import (
    _make_structure_geometry,
    build_classic_patterns_payload,
    detect_triangles,
)
from app.services.structure.snapshot_service import StructureSnapshotService
from app.services.structure.target_progress import target_progress

START = datetime(2026, 10, 18, 16, tzinfo=UTC)
WEEK = timedelta(weeks=1)


def inputs(closes, bullish=False):
    levels = (
        {"breakout_confirm": "100", "take_profit_1": "105", "take_profit_2": "110"}
        if bullish
        else {
            "breakdown_confirm": "4100.72",
            "take_profit_1": "3863.34",
            "take_profit_2": "3716.64",
        }
    )
    primary = {
        "id": "triangle",
        "status": "breakout_confirmed" if bullish else "breakdown_confirmed",
        "display_range": {"projection_end_index": 1, "projection_end_time": START.isoformat()},
        "levels": {**levels, "invalidation": "95" if bullish else "4338.10"},
    }
    snapshot = SimpleNamespace(
        instrument_id="xaut-usdt", timeframe="1w", classic_patterns={"primary": primary}
    )
    bars = [
        CandleRead(
            candle_id=i,
            instrument_id="xaut-usdt",
            timeframe="1w",
            ts_open=START + (i - 1) * WEEK,
            open=value,
            high=Decimal(value) + 20,
            low=Decimal(value) - 20,
            close=value,
            volume=1,
            source="OKX",
        )
        for i, value in enumerate(closes)
    ]
    return snapshot, bars


def test_gold_weekly_closed_targets_survive_rebound_and_exclude_preconfirmation():
    snapshot, bars = inputs(["3600", "3995.8", "3875.1", "4054.1", "3820.8", "3552.8", "3657.1"])
    early = target_progress(snapshot, bars, as_of=START + 3 * WEEK)
    assert early.first_target_closed_at is None
    progress = target_progress(snapshot, bars, as_of=START + 6 * WEEK)
    assert progress.first_target_closed_at == START + 4 * WEEK
    assert progress.second_target_closed_at == START + 5 * WEEK


def test_bullish_equality_and_exact_precision():
    snapshot, bars = inputs(["115", "101", "104.99999999999999999999", "110", "102"], bullish=True)
    assert target_progress(snapshot, bars, as_of=START + 2 * WEEK).first_target_closed_at is None
    progress = target_progress(snapshot, bars, as_of=START + 4 * WEEK)
    assert progress.first_target_closed_at == progress.second_target_closed_at == START + 3 * WEEK


@pytest.mark.parametrize("interruption", ["invalidated", "gap", "source", "anchor", "unconfirmed"])
def test_cannot_claim_later_target_without_valid_path(interruption):
    snapshot, bars = inputs(["3990", "3995", "3863.34", "4340", "3550"])
    primary = snapshot.classic_patterns["primary"]
    if interruption == "gap":
        del bars[3]
    elif interruption == "source":
        bars[3] = bars[3].model_copy(update={"source": "other"})
    elif interruption == "anchor":
        primary["display_range"]["projection_end_index"] = 0
    elif interruption == "unconfirmed":
        primary["status"] = "forming"
    result = target_progress(snapshot, bars, as_of=START + 6 * WEEK)
    if interruption in {"anchor", "unconfirmed"}:
        assert result is None
    else:
        assert result.first_target_closed_at == START + 2 * WEEK
        assert result.second_target_closed_at is None
        assert result.invalidated_closed_at == (
            START + 3 * WEEK if interruption == "invalidated" else None
        )


@pytest.mark.parametrize("bullish", [False, True])
def test_same_triangle_targets_remain_frozen_after_return_inside(bullish):
    kind = "ascending_triangle" if bullish else "descending_triangle"
    _, _, highs, lows = shape(kind)
    rows = candle_reads(kind)
    instrument, timeframe = rows[0].instrument_id, rows[0].timeframe
    extreme = Decimal("125" if bullish else "85")

    def publish(rows):
        (candidate,) = detect_triangles(rows, highs, lows)
        patterns = build_classic_patterns_payload(instrument, timeframe, rows, [candidate])
        return SimpleNamespace(
            instrument_id=instrument,
            timeframe=timeframe,
            classic_patterns=patterns,
            geometry=[
                _make_structure_geometry(instrument, timeframe, g, candidate)
                for g in candidate["geometry"]
            ],
        )

    # A price excursion before confirmation of the final pivot is not a hit.
    rows[91] = rows[91].model_copy(update={"close": extreme})
    cutoff = rows[-1].ts_open + timedelta(hours=4)
    assert target_progress(publish(rows), rows, as_of=cutoff) is None
    for i in (95, 99):
        rows[i] = rows[i].model_copy(update={"close": extreme})
    before = publish(rows)
    confirmed = target_progress(before, rows, as_of=cutoff)
    assert confirmed.confirmation_closed_at == confirmed.second_target_closed_at == rows[96].ts_open
    rows[-1] = rows[-1].model_copy(update={"close": Decimal("108" if bullish else "101")})
    after = publish(rows)
    assert after.classic_patterns["primary"]["status"] == "forming"
    assert (
        after.classic_patterns["primary"]["levels"]["take_profit_2"]
        != confirmed.confirmed_levels["take_profit_2"]
    )
    assert target_progress(after, rows, as_of=cutoff) == confirmed
    assert target_progress(after, rows, as_of=rows[95].ts_open) is None
    # A mismatched source between formation and breakout breaks the proof.
    rows[93] = rows[93].model_copy(update={"source": "unrelated"})
    assert target_progress(after, rows, as_of=cutoff) is None


@pytest.mark.parametrize("with_reversal", [False, True])
def test_read_legacy_nonempty_progress_rebuilds_missing_frozen_levels(monkeypatch, with_reversal):
    snapshot, bars = inputs(["3990", "3995", "3863.34", "3550"])
    service = StructureSnapshotService(None)
    payload = service._build_bundle_from_candles(
        "xaut-usdt", "1w", bars, cache_state="fresh", include_geometry=True
    ).model_dump(mode="json")
    payload["snapshot"]["classic_patterns"] = snapshot.classic_patterns
    watch = {"id": "separate-w", "pattern_type": "double_bottom", "stage": "testing_second_extreme"}
    if with_reversal:
        payload["snapshot"]["classic_patterns"]["reversals"] = [watch]
    payload["target_progress"] = {
        "pattern_id": "triangle",
        "first_target_closed_at": (START + 2 * WEEK).isoformat(),
    }
    cache = SimpleNamespace(payload_json=payload, snapshot_at=START + 3 * WEEK)
    monkeypatch.setattr("app.services.structure.snapshot_service.cache_status", lambda _: "fresh")
    result = service._bundle_from_cache(cache, candles=[], timeframe="1w")
    assert result.target_progress is None
    if with_reversal:
        assert result.snapshot.classic_patterns["primary"] is None
        assert result.snapshot.classic_patterns["reversals"] == [watch]
    else:
        assert result.snapshot.classic_patterns is None
    assert result.retired_pattern.progress.confirmation_closed_at == START + WEEK
    assert result.retired_pattern.progress.confirmed_levels["take_profit_2"] == "3716.64"
    assert result.retired_pattern.ended_at == START + 3 * WEEK
    assert "confirmed_levels" not in payload["target_progress"]


@pytest.mark.parametrize("terminal", ["second_target_closed_at", "invalidated_closed_at"])
async def test_published_retirement_starts_a_fresh_search_on_each_refresh(monkeypatch, terminal):
    rows = candle_reads("rectangle_range", length=220)
    cutoff = rows[100].ts_open
    history = StructureRetiredPatternRead(
        display_name="旧形态",
        pattern_type="descending_triangle",
        progress=StructureTargetProgressRead(pattern_id="old", **{terminal: cutoff}),
    )
    service = StructureSnapshotService(None)
    first = service._build_bundle_from_candles(
        rows[0].instrument_id,
        "4h",
        rows[:101],
        include_geometry=True,
        cache_state="fresh",
        retirement=history,
    )
    assert first.snapshot.classic_patterns["primary"] is None
    assert isinstance(first.snapshot.classic_patterns["reversals"], list)
    assert not any(item.system == "classic" for item in first.snapshot.geometry)
    cache = SimpleNamespace(payload_json=first.model_dump(mode="json"), snapshot_at=cutoff)
    monkeypatch.setattr(service, "_get_cached_bundle", AsyncMock(return_value=cache))
    monkeypatch.setattr("app.services.structure.snapshot_service.cache_status", lambda _: "fresh")
    new = await service._build_for_publication(
        rows[0].instrument_id,
        "4h",
        rows,
        include_geometry=True,
        candles_limit=220,
    )
    assert new.retired_pattern == history
    primary = new.snapshot.classic_patterns["primary"]
    assert primary["id"] != "old"
    assert datetime.fromisoformat(primary["display_range"]["start_time"]) >= cutoff
    assert primary["display_range"]["start_index"] >= 100
