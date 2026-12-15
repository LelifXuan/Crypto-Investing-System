from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.schemas.market import CandleRead
from app.services.structure.neckline import refine_neckline_band
from app.services.structure.reversals import reversal_observations, reversal_scenarios
from app.services.structure.snapshot_service import StructureSnapshotService

BASE = datetime(2026, 1, 1, tzinfo=UTC)
STEM = [70, 72, 74, 78, 83, 93, 110, 103, 96, 92, 88, 85, 89, 93]
LOWER = [91, 90, 84, 93, 94, 80, 91, 90, 82, 92, 93]


def _rows(values, *, top=True, start=BASE, hours=4):
    rows = []
    for i, value in enumerate(values):
        price = Decimal(value)
        low = Decimal(80) if hours == 4 and i == 11 else price
        high = price
        if not top:
            price, low, high = 220 - price, 220 - high, 220 - low
        rows.append(
            CandleRead(
                candle_id=i,
                instrument_id="BTC",
                source="fixture",
                timeframe=f"{hours}h",
                ts_open=start + timedelta(hours=i * hours),
                open=price,
                high=high,
                low=low,
                close=price,
                volume=i + 1,
            )
        )
    return rows


def _observation(values, top=True):
    items = reversal_observations("BTC", "4h", _rows(values, top=top))
    kind = "double_top" if top else "double_bottom"
    return next((item for item in items if item["pattern_type"] == kind), None)


@pytest.mark.parametrize("top", [True, False])
@pytest.mark.parametrize(
    "right,variants",
    [
        (108, ("equal", "equal")),
        (100, ("left_higher", "left_lower")),
        (120, ("right_higher", "right_lower")),
    ],
)
def test_all_variants_are_reference_only_and_use_original_near_tolerance(top, right, variants):
    values = STEM + [right]
    observation = _observation(values, top)
    assert observation["variant"] == variants[0 if top else 1]
    assert observation["stage"] == "testing_second_extreme"
    assert observation["neckline_band"] == (
        {"low": "80", "high": "85"} if top else {"low": "135", "high": "140"}
    )
    assert observation["volume_evidence"]["confirmation"] is None
    active, _ = reversal_scenarios("BTC", "4h", _rows(values, top=top))
    assert bool(active) == (right == 108)
    if active:
        assert active[0]["anchors"] == observation["anchors"]
        assert "variant" not in active[0] and "neckline_band" not in active[0]


@pytest.mark.parametrize("top", [True, False])
def test_asymmetric_gate_preserves_spacing_and_intervening_extremes(top):
    # Exactly 35% of a depth of 30. No rounding at the inclusive boundary.
    assert _observation(STEM + ["120.50"], top)
    assert _observation(STEM + ["120.500000000000000001"], top) is None
    assert _observation(STEM + ["99.499999999999999999"], top) is None
    early = STEM[:12] + [101, 119, 111]
    assert _observation(early, top) is None
    assert _observation(early + [119], top)["anchors"][-1]["index"] == 15
    # A bar that sets a new neck also sets a stronger premature outer wick.
    rows = _rows(STEM + [110], top=top)
    rows[11] = rows[11].model_copy(update={"high": Decimal(121)} if top else {"low": Decimal(99)})
    assert not reversal_observations("BTC", "4h", rows)


@pytest.mark.parametrize("top", [True, False])
def test_provisional_extreme_can_extend_without_skipping_a_neck_or_a_mature_break(top):
    values = STEM + [100, 106, 112, 119]
    item = _observation(values, top)
    assert item["variant"] == ("right_higher" if top else "right_lower")
    assert item["anchors"][-1]["index"] == len(values) - 1
    assert _observation(STEM + [100, 98, 92, 86, 119], top) is None
    rows = _rows(values, top=top)
    rows[-1] = rows[-1].model_copy(update={"low": Decimal(80)} if top else {"high": Decimal(140)})
    assert all(
        candidate["pattern_type"] != item["pattern_type"]
        for candidate in reversal_observations("BTC", "4h", rows)
    )


@pytest.mark.parametrize("top", [True, False])
def test_reclaimed_observation_matches_legacy_anchors_without_rewriting_legacy_state(top):
    rows = _rows(STEM + [108, 98, 92, 80, 79, 83, 87], top=top)
    bundle = StructureSnapshotService(None)._build_bundle_from_candles(
        "BTC", "4h", rows, include_geometry=True, cache_state="fresh"
    )
    patterns = bundle.model_dump(mode="json")["snapshot"]["classic_patterns"]
    kind = "double_top" if top else "double_bottom"
    original = next(item for item in patterns["reversals"] if item["pattern_type"] == kind)
    reference = next(
        item for item in patterns["reversal_observations"] if item["pattern_type"] == kind
    )
    assert original["stage"] == "confirmed" and reference["stage"] == "reclaimed"
    assert original["id"] != reference["id"]
    assert len(reference["anchors"]) == 3
    assert reference["anchors"] == original["anchors"]
    assert reference["confirmation_time"] == original["confirmation_time"]


@pytest.mark.parametrize("top", [True, False])
def test_closes_drive_stages_without_moving_the_band_or_retroactive_clocks(top):
    values = STEM + [100, 98, 92, 80]
    waiting = _observation(values, top)
    assert waiting["stage"] == "awaiting_neckline" and waiting["confirmation_time"] is None
    confirmed = _observation(values + [79], top)
    assert confirmed["stage"] == "confirmed"
    assert confirmed["confirmation_time"] == (BASE + timedelta(hours=19 * 4)).isoformat()
    assert confirmed["volume_evidence"] == {
        "first": "7",
        "second": "15",
        "confirmation": "19",
        "second_vs_first": "higher",
        "confirmation_vs_second": "higher",
    }
    assert _observation(values + [79, 86], top)["retest_time"] is None
    retest = _observation(values + [79, 80, 85], top)
    assert retest["stage"] == "retested" and retest["reclaim_time"] is None
    assert retest["retest_time"] == (BASE + timedelta(hours=20 * 4)).isoformat()
    reclaim = _observation(values + [79, 80, 85, 86], top)
    assert reclaim["stage"] == "reclaimed"
    latest = _observation(values + [79, 80, 85, 86, 78], top)
    assert latest["stage"] == "confirmed"
    assert latest["retest_time"] == retest["retest_time"]
    assert latest["reclaim_time"] == reclaim["latest_closed_at"]
    for field in ("id", "anchors", "levels", "neckline_band", "confirmation_time"):
        assert latest[field] == confirmed[field]
    for last in (50, 111):
        assert _observation(values + [79, last], top) is None


def test_lowest_close_and_lowest_wick_can_be_on_different_bars():
    rows = _rows(STEM + [100, 98, 92, 80])
    rows[10] = rows[10].model_copy(update={"close": Decimal(82), "low": Decimal(81)})
    rows[-1] = rows[-1].model_copy(update={"low": Decimal(76)})
    item = next(
        obs
        for obs in reversal_observations("BTC", "4h", rows)
        if obs["pattern_type"] == "double_top"
    )
    assert item["neckline_band"] == {"low": "80", "high": "82"}
    assert item["confirmation_time"] is None
    rows[10] = rows[10].model_copy(update={"source": "other"})
    assert not reversal_observations("BTC", "4h", rows)


def _refine(rows, top=True, **params):
    end = BASE + timedelta(hours=len(LOWER))
    options = {
        "instrument_id": "BTC",
        "source": "fixture",
        "timeframe": "1h",
        "left_at": BASE,
        "right_at": end,
        "as_of": end,
        "outer_low": "80" if top else "135",
        "outer_high": "85" if top else "140",
        "pattern_type": "double_top" if top else "double_bottom",
    }
    return refine_neckline_band(rows, **(options | params))


@pytest.mark.parametrize("top", [True, False])
def test_two_neighbor_confirmation_and_nearest_strict_swing_on_either_side(top):
    rows = _rows(LOWER + [70], top=top, hours=1)
    result = _refine(rows, top)
    assert result["status"] == "refined" and result["sensitive"]
    assert (result["low"], result["high"]) == (("82", "84") if top else ("136", "138"))
    for side, index in (("left", 2), ("right", 8)):
        assert result[side]["time"] == rows[index].ts_open.isoformat()
        assert result[side]["confirmed_at"] == rows[index + 3].ts_open.isoformat()
    # The older valid point at index 2 must not displace the nearer one.
    longer = _rows([91, 90, 83] + LOWER, hours=1, top=top)
    end = BASE + timedelta(hours=len(longer))
    result = _refine(longer, top, right_at=end, as_of=end)
    assert result["left"]["time"] == longer[5].ts_open.isoformat()


def test_incomplete_or_mixed_evidence_cannot_shrink_the_band():
    rows = _rows(LOWER, hours=1)
    assert _refine(rows, as_of=rows[-1].ts_open)["reason"] == "window_not_closed"
    assert _refine(rows[:-1])["reason"] == "discontinuous_history"
    assert _refine(rows, outer_low="79")["reason"] == "outer_extreme_mismatch"
    for update in (
        {"source": "elsewhere"},
        {"instrument_id": "ETH"},
        {"timeframe": "4h"},
        {"low": Decimal(80)},
        {"low": Decimal(82)},
    ):
        modified = rows.copy()
        modified[2] = rows[2].model_copy(update=update)
        result = _refine(modified)
        assert result["status"] == "unchanged" and result["reason"]
        assert (result["low"], result["high"]) == ("80", "85")
    for left in ([90, 85, 93], [84, 84, 93]):
        # Outer endpoint and plateau are not strict interior swings.
        test_rows = _rows([91, *left, *LOWER[4:]], hours=1)
        assert _refine(test_rows)["reason"] == "missing_flanking_swing"


def test_session_calendar_allows_only_known_breaks():
    rows = _rows(LOWER, hours=1)
    for row in rows[5:]:
        row.ts_open += timedelta(hours=2)
    end = rows[-1].ts_open + timedelta(hours=1)
    assert _refine(rows, right_at=end, as_of=end)["status"] == "unchanged"
    params = {"right_at": end, "as_of": end, "session_opens": [r.ts_open for r in rows]}
    assert _refine(rows, **params)["status"] == "refined"
    assert _refine(rows[1:], **params)["status"] == "unchanged"


@pytest.mark.parametrize("filtered", [True, False])
async def test_publication_uses_only_verified_archived_children_and_preserves_main(filtered):
    parent = _rows(STEM + [100, 98, 92, 80, 72])
    start = parent[7].ts_open
    lower = _rows([100] * 11 + LOWER + [90] * 6, start=start, hours=1)
    archive = AsyncMock(return_value=lower)
    repo = SimpleNamespace(list_candles=archive)
    if filtered:
        repo.list_candles_filtered = archive
    service = StructureSnapshotService(repo)
    service._get_cached_bundle = AsyncMock(return_value=None)

    async def publish():
        return await service._build_for_publication(
            "BTC", "4h", parent, include_geometry=True, candles_limit=None
        )

    original = service._build_bundle_from_candles(
        "BTC", "4h", parent, include_geometry=True, cache_state="fresh"
    )
    bundle = await publish()
    archive.assert_awaited_once()
    assert archive.await_args.args == ("BTC", "1h")
    assert archive.await_args.kwargs["verified_only"] is True
    if filtered:
        assert archive.await_args.kwargs["from_ts"] == start
        assert archive.await_args.kwargs["to_ts"] == parent[14].ts_open
        assert archive.await_args.kwargs["source"] == "fixture"
    patterns = bundle.model_dump(mode="json")["snapshot"]["classic_patterns"]
    (observation,) = patterns["reversal_observations"]
    inner = observation.pop("refinement")
    assert inner["status"] == "refined" and inner["timeframe"] == "1h"
    assert patterns == original.model_dump(mode="json")["snapshot"]["classic_patterns"]
    assert bundle.candles == parent and bundle.target_progress == original.target_progress
    archive.return_value = []
    bundle = await publish()
    (item,) = bundle.snapshot.classic_patterns["reversal_observations"]
    assert item["refinement"]["reason"] == "no_closed_bars"
    assert item["neckline_band"] == observation["neckline_band"]


@pytest.mark.parametrize("top", [True, False])
def test_mixed_support_and_resistance_must_straddle_the_center_and_be_ordered(top):
    values = [91, 90, 82, 93, 94, 80, 81, 82, 84, 83, 82]
    rows = _rows(values, top=top, hours=1)
    result = _refine(rows, top)
    assert (result["low"], result["high"]) == (("82", "84") if top else ("136", "138"))
    assert [result[k]["role"] for k in ("left", "right")] == (
        ["support", "resistance"] if top else ["resistance", "support"]
    )
    assert result["right"]["confirmed_at"] == (BASE + timedelta(hours=11)).isoformat()
    # The support is now above resistance. Do not sort a crossed pair into a zone.
    values[2] = Decimal("84.5")
    assert _refine(_rows(values, top=top, hours=1), top)["status"] == "unchanged"


@pytest.mark.parametrize(
    ("parent", "hours", "child", "step"),
    [("1w", 168, "1d", 24), ("1d", 24, "4h", 4), ("4h", 4, "1h", 1), ("1h", 1, None, None)],
)
async def test_publication_uses_one_adjacent_period_only(parent, hours, child, step):
    from app.services.structure.neckline import NECKLINE_LOWER

    assert NECKLINE_LOWER.get(parent) == child
    # The hourly detector needs four bars between the trough and second peak.
    rows = _rows(STEM + ([97, 100] if parent == "1h" else [100]) + [98, 92, 80, 72])
    for i, row in enumerate(rows):
        row.timeframe = parent
        row.ts_open = BASE + timedelta(hours=hours * i)
    archive = AsyncMock(return_value=[])
    service = StructureSnapshotService(SimpleNamespace(list_candles=archive))
    service._get_cached_bundle = AsyncMock(return_value=None)
    if child:
        length = 7 * hours // step
        values = [100] * 3 + LOWER + [90] * (length - 14)
        children = _rows(values, start=rows[7].ts_open, hours=1)
        for i, row in enumerate(children):
            row.ts_open = rows[7].ts_open + timedelta(hours=step * i)
            row.timeframe = child
        archive.return_value = children
    bundle = await service._build_for_publication(
        "BTC", parent, rows, include_geometry=True, candles_limit=None
    )
    observations = bundle.snapshot.classic_patterns["reversal_observations"]
    assert observations
    if child:
        archive.assert_awaited_once_with("BTC", child, limit=841, verified_only=True)
        result = observations[0]["refinement"]
        assert result["timeframe"] == child and result["status"] == "refined"
        assert result["left"]["role"] == result["right"]["role"] == "support"
    else:
        archive.assert_not_awaited()
        assert "refinement" not in observations[0]
