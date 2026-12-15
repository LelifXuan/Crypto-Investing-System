from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.schemas.market import CandleRead
from app.services.structure.reversals import reversal_scenarios

BASE = datetime(2026, 9, 1, tzinfo=UTC)
TOP = [94, 95, 96, 99, 102, 106, 112, 108, 104, 102, 101, 100, 102, 104, 106, 108, 111]


def project(values, top=True, gap=None, corrupt=None):
    rows = []
    for index, value in enumerate(values):
        price = Decimal(str(value)) if top else Decimal(220) - Decimal(str(value))
        rows.append(
            CandleRead(
                candle_id=index,
                source="fixture",
                timeframe="4h",
                instrument_id="BTC",
                open=price,
                volume=1,
                ts_open=BASE + timedelta(hours=4 * (index + int(gap is not None and index >= gap))),
                high=price,
                low=price,
                close=price,
            )
        )
    if corrupt:
        rows[13] = rows[13].model_copy(update=corrupt)
    groups = reversal_scenarios("BTC", "4h", rows)
    return tuple(
        next(
            (x for x in group if x["pattern_type"] == ("double_top" if top else "double_bottom")),
            None,
        )
        for group in groups
    )


@pytest.mark.parametrize("top", [True, False])
def test_prefix_from_second_test_to_frozen_confirmation_and_resolution(top):
    assert project(TOP[:-1], top)[0] is None
    observed, _ = project(TOP, top)
    assert observed["stage"] == "testing_second_extreme"
    assert [a["index"] for a in observed["anchors"]] == [6, 11, 16]
    assert observed["confirmation_time"] is None
    assert observed["levels"]["pattern_height"] == "12"
    assert observed["levels"]["take_profit_1"] == ("88" if top else "132")
    waiting = TOP + [109, 106, 102, 100]
    mature, _ = project(waiting, top)
    assert mature["stage"] == "awaiting_neckline" and mature["id"] == observed["id"]
    confirmed, _ = project(waiting + [99], top)
    assert confirmed["stage"] == "confirmed" and confirmed["levels"] == observed["levels"]
    assert confirmed["confirmation_time"] == (BASE + timedelta(hours=4 * 22)).isoformat()
    assert project(waiting + [99, 102], top)[0]["stage"] == "confirmed"
    live, recent = project(waiting + [99, 88, 101, 99], top)
    assert recent["stage"] == "completed" and recent["id"] == confirmed["id"]
    assert live is None or live["id"] != confirmed["id"]
    _, invalid = project(waiting + [99, 113], top)
    assert invalid["stage"] == "invalidated"
    assert project(TOP + [113, 99], top)[1] is None
    assert project(TOP, top, gap=13)[0] is None


def test_mature_outer_test_survives_a_newer_nested_test():
    tail = [106, 103, 100.5, 102, 105, 107, 109, 107, 105, 104, 105, 106, 108.5]
    inner, _ = project(tail)
    assert inner["stage"] == "testing_second_extreme" and inner["levels"]["neckline"] == "104"
    previous, _ = project(TOP + tail[:-1])
    best, _ = project(TOP + tail)
    assert best["id"] == previous["id"] and best["stage"] == "awaiting_neckline"
    assert best["levels"]["neckline"] != inner["levels"]["neckline"]


def test_published_bundle_keeps_reversal_across_an_unrelated_region_retirement():
    from app.schemas.structure import StructureRetiredPatternRead, StructureTargetProgressRead
    from app.services.structure.snapshot_service import StructureSnapshotService

    rows = [
        CandleRead(
            candle_id=i,
            instrument_id="BTC",
            timeframe="4h",
            ts_open=BASE + timedelta(hours=i * 4),
            open=v,
            high=v,
            low=v,
            close=v,
            volume=1,
            source="fixture",
        )
        for i, v in enumerate(TOP)
    ]
    previous = StructureRetiredPatternRead(
        display_name="旧通道",
        pattern_type="channel",
        progress=StructureTargetProgressRead(
            pattern_id="old", second_target_closed_at=rows[-2].ts_open
        ),
    )
    bundle = StructureSnapshotService(None)._build_bundle_from_candles(
        "BTC",
        "4h",
        rows,
        include_geometry=True,
        cache_state="fresh",
        retirement=previous,
    )
    (item,) = bundle.snapshot.classic_patterns["reversals"]
    assert item["stage"] == "testing_second_extreme"
    assert item["anchors"][0]["index"] == 6 and bundle.retired_pattern == previous


@pytest.mark.parametrize(
    "corrupt",
    [
        {"instrument_id": "ETH"},
        {"source": "second_exchange"},
        {"timeframe": "1d"},
        {"open": Decimal(1000)},
        {"volume": Decimal(-1)},
    ],
)
def test_no_reversal_links_invalid_or_foreign_bars(corrupt):
    assert project(TOP, corrupt=corrupt) == (None, None)


@pytest.mark.parametrize("top", [True, False])
def test_spacing_cannot_hide_an_outer_extreme(top):
    # The second bar after the neck is too early to anchor, but still counts.
    assert project(TOP[:12] + [105, 118, 111, 99], top) == (None, None)
    # Inside tolerance, only an equally strong or stronger later test qualifies.
    early = TOP[:12] + [105, 111, 110]
    assert project(early, top) == (None, None)
    live, _ = project(early + [111], top)
    assert [a["index"] for a in live["anchors"]] == [6, 11, 15]


@pytest.mark.parametrize("top", [True, False])
def test_new_neck_bar_does_not_erase_its_own_outer_wick(top):
    wick = {"high": Decimal(118)} if top else {"low": Decimal(102)}
    assert project(TOP[:13] + [99, 103, 106, 111, 98], top, corrupt=wick) == (None, None)


@pytest.mark.parametrize("top,limit", [(True, "115.92"), (False, "115.78")])
def test_equal_tolerance_retest_is_allowed_and_confirmation_freezes_anchors(top, limit):
    # 3.5% of 112 (top) or 108 (bottom) is smaller than 35% of the depth.
    tested = TOP[:12] + [limit, 105, limit, 99]
    confirmed, _ = project(tested, top)
    assert confirmed["stage"] == "confirmed"
    assert confirmed["anchors"][-1]["index"] == 14
    _, resolved = project(tested + [120], top)
    assert resolved["stage"] == "invalidated"
    for key in ("levels", "anchors", "confirmation_time"):
        assert resolved[key] == confirmed[key]


def test_xmu_daily_cannot_confirm_a_bottom_above_the_intervening_low():
    # OKX XMU-USDT 1D, closed OHLCV. Low 549.21 is two bars after 723.31.
    samples = [
        ("757.01", "792.94", "718.37", "737.23", "5656.310439"),
        ("736.47", "738.84", "667.88", "686.28", "1915.755122"),
        ("685.73", "754.31", "684.08", "702.4", "4148.348543"),
        ("702.64", "760.73", "688.24", "727.09", "2675.063282"),
        ("726.64", "736.02", "612", "619.36", "6436.440541"),
        ("620.08", "624.82", "585.25", "608.31", "6262.958596"),
        ("608.84", "620.21", "605.31", "618.21", "1361.67266"),
        ("617.63", "720.83", "611", "708.26", "6302.754709"),
        ("706.74", "723.31", "623.77", "628.08", "3768.311268"),
        ("627.9", "639", "558.4", "561", "4200.629036"),
        ("561.09", "625.32", "549.21", "610.05", "3053.785371"),
        ("610.1", "650.94", "603.87", "637.29", "2361.049581"),
        ("636.87", "654.49", "634.76", "641.4", "1099.301361"),
        ("641.23", "667.43", "640.43", "663.18", "1198.941481"),
        ("663.31", "693.31", "655.61", "687.15", "2781.247254"),
        ("687.02", "720.09", "684.97", "710.22", "2990.322281"),
        ("710.35", "759.83", "703.24", "735.53", "2707.524595"),
    ]
    rows = [
        CandleRead(
            candle_id=i,
            instrument_id="xmu-usdt",
            timeframe="1d",
            ts_open=datetime(2026, 11, 15, 16, tzinfo=UTC) + timedelta(days=i),
            open=o,
            high=h,
            low=low,
            close=c,
            volume=v,
            source="okx:history-candles",
        )
        for i, (o, h, low, c, v) in enumerate(samples)
    ]
    active, recent = reversal_scenarios("xmu-usdt", "1d", rows)
    assert not any(item["pattern_type"] == "double_bottom" for item in active + recent)


async def test_fresh_ttl_cannot_hide_an_outdated_reversal_detector(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from test_classic_geometry_contract import candle_reads

    from app.services.structure.snapshot_service import (
        REFERENCE_DETECTOR_VERSION,
        StructureSnapshotService,
    )

    rows = candle_reads("rectangle_range")
    instrument = rows[0].instrument_id
    service = StructureSnapshotService(None)
    bundle = service._build_bundle_from_candles(
        instrument, "4h", rows, include_geometry=True, cache_state="fresh"
    )
    wire = bundle.model_dump(mode="json")
    old = REFERENCE_DETECTOR_VERSION.replace(":mw-prefix-v2:", ":mw-prefix-v1:")
    wire["snapshot"]["detector_version"] = old
    cache = SimpleNamespace(payload_json=wire, snapshot_at=bundle.snapshot.generated_at)
    monkeypatch.setattr(service, "_load_candles", AsyncMock(return_value=rows))
    monkeypatch.setattr(service, "_get_cached_bundle", AsyncMock(return_value=cache))
    monkeypatch.setattr("app.services.structure.snapshot_service.cache_status", lambda _: "fresh")
    result = await service.get_bundle(instrument, "4h")
    assert result.is_stale and result.cache_state == "stale"
    assert result.snapshot.detector_version == old != bundle.snapshot.detector_version
