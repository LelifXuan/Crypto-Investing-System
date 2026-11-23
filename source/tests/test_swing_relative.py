"""Reference swing invariants, incomplete data and observation semantics."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from types import SimpleNamespace

import pytest

from app.services.structure import ScoreBundle, ScoringConfig, StructureFusionEngine
from app.services.structure.common import Pivot
from app.services.structure.swing import SwingScorer
from app.services.structure.swing_math import SWING_FORMULA_VERSION, measure, symmetry


def sample(scale="1", n=32):
    with localcontext() as ctx:
        ctx.prec = 256
        factor = Decimal(scale)
        candles = []
        for i in range(n):
            close = Decimal(100 + i // 6 * 2 + [0, 3, 7, 10, 7, 3][i % 6]) * factor
            candles.append(
                SimpleNamespace(
                    ts_open=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=4 * i),
                    open=close,
                    high=close + factor,
                    low=close - factor,
                    close=close,
                    volume=Decimal(0),
                )
            )
        pivots = [
            Pivot(index=i, ts=candles[i].ts_open, price=float(getattr(candles[i], kind)), kind=kind)
            for i, kind in [(i, "high" if i % 6 == 3 else "low") for i in range(3, n - 2, 3)]
        ]
        return candles, pivots


def detect(candles, pivots=None, instrument="fixture"):
    return SwingScorer(ScoringConfig()).detect(instrument, "4h", candles, pivots)


@pytest.mark.parametrize("scale", ["1e-100", "1e-24", "1e-6", "1", "1e6", "1e24", "1e100"])
def test_same_trajectory_has_exact_same_measurements_at_every_price_scale(scale):
    candles, pivots = sample(scale)
    expected = detect(*sample())
    result = detect(candles, pivots)
    assert result.score.metadata["availability"] == "ready"
    for key in ("direction_score", "quality", "confidence", "freshness", "effective_score"):
        assert getattr(result.score, key) == getattr(expected.score, key), key
    assert result.score.direction == expected.score.direction
    assert result.score.evidence_count == expected.score.evidence_count
    for original, scaled in zip(
        expected.geometry[0].points_json, result.geometry[0].points_json, strict=True
    ):
        for key in ("price", "candle_high", "candle_low"):
            assert isinstance(scaled[key], str)
            assert Fraction(Decimal(scaled[key])) == Fraction(Decimal(original[key])) * Fraction(
                Decimal(scale)
            )


def test_symmetry_uses_last_six_anchors_instead_of_first_six():
    stable = [Fraction(v) for v in (10, 20, 10, 20, 10, 20)]
    assert symmetry([Fraction(1000), Fraction(1), *stable]) == symmetry(stable) == 1
    irregular = [Fraction(v) for v in (10, 20, 10, 20, 10, 80)]
    assert symmetry([*stable, *irregular]) == symmetry(irregular) < 1


@pytest.mark.parametrize(
    "kind",
    [
        "empty",
        "short",
        "no_pivots",
        "one_side",
        "flat",
        "gap",
        "nan",
        "missing",
        "zero",
        "negative",
        "ohlc",
        "precision",
        "anchor_clock",
        "anchor_price",
        "future_anchor",
        "order",
    ],
)
def test_incomplete_or_invalid_input_never_publishes_a_confirmed_market_structure(kind):
    candles, pivots = sample()
    if kind == "empty":
        candles, pivots = [], []
    elif kind == "short":
        candles, pivots = candles[:7], pivots[:1]
    elif kind == "no_pivots":
        pivots = []
    elif kind == "one_side":
        pivots = [p for p in pivots if p.kind == "high"]
    elif kind == "flat":
        for c in candles:
            c.open = c.high = c.low = c.close = Decimal(100)
        pivots = [
            Pivot(ts=candles[i].ts_open, index=i, price=100, kind=k)
            for i, k in [(3, "high"), (6, "low"), (9, "high"), (12, "low")]
        ]
    elif kind == "gap":
        candles[-1].ts_open += timedelta(hours=4)
    elif kind in {"nan", "missing", "zero", "negative", "precision"}:
        candles[-1].close = {
            "nan": Decimal("NaN"),
            "missing": None,
            "zero": Decimal(0),
            "negative": Decimal(-1),
            "precision": Decimal("1e129"),
        }[kind]
    elif kind == "ohlc":
        candles[-1].high = Decimal(1)
    elif kind == "anchor_clock":
        pivots[-1].ts += timedelta(hours=1)
    elif kind == "anchor_price":
        pivots[-1].price += 1
    elif kind == "future_anchor":
        pivots.append(
            Pivot(ts=candles[-1].ts_open, index=31, price=float(candles[-1].high), kind="high")
        )
    elif kind == "order":
        pivots[1], pivots[2] = pivots[2], pivots[1]
    result = detect(candles, pivots)
    assert result.score.direction == "unavailable"
    assert (
        result.score.confidence
        == result.score.quality
        == result.score.freshness
        == result.score.evidence_count
        == 0
    )
    assert result.active_items == result.events == result.alerts == []
    assert result.score.metadata["availability"] != "ready"


@pytest.mark.parametrize("bad", [None, Decimal("NaN"), Decimal("Infinity"), Decimal(0)])
def test_invalid_candles_are_checked_before_default_pivot_detection(bad):
    candles, _ = sample()
    candles[-1].high = bad
    assert detect(candles).score.direction == "unavailable"


def test_actual_zero_displacement_is_not_treated_as_missing():
    candles, pivots = sample()
    for c in candles[-8:]:
        c.open = c.close = Decimal(110)
        c.high = Decimal(120)
        c.low = Decimal(100)
    pivots = pivots[:-2]
    measured = measure(candles, pivots, "4h")
    assert measured["availability"] == "ready"
    assert measured["displacement"] == 0
    assert measured["close_displacement_state"] == "flat_close_window"


def test_observation_identity_is_anchor_bound_and_events_do_not_claim_break_confirmation():
    candles, pivots = sample()
    frozen = deepcopy((candles, pivots))
    first = detect(candles, pivots)
    item = first.active_items[0]
    event = first.events[0]
    assert item.lifecycle_status == event.status == "observed"
    assert item.confirmation_ts is event.confirmation_bar_ts is None
    assert event.event_ts == candles[-1].ts_open + timedelta(hours=4)
    assert SWING_FORMULA_VERSION in event.dedupe_key
    assert "突破强度" not in " ".join(first.score.top_reasons)
    assert all(isinstance(p["price"], str) for g in first.geometry for p in g.points_json)
    assert isinstance(item.key_levels_json["last_close"], str)
    candles.append(deepcopy(candles[-1]))
    candles[-1].ts_open += timedelta(hours=4)
    next_bar = detect(candles, pivots)
    assert next_bar.active_items[0].structure_id == item.structure_id
    assert next_bar.events[0].dedupe_key != event.dedupe_key
    assert detect(*frozen, instrument="other").active_items[0].structure_id != item.structure_id
    assert detect(*frozen).events[0].dedupe_key == event.dedupe_key
    assert detect(frozen[0], frozen[1][1:]).active_items[0].structure_id != item.structure_id
    assert detect(frozen[0], frozen[1][:-1]).active_items[0].structure_id != item.structure_id


def test_decimal_spelling_does_not_change_anchor_identity():
    candles, pivots = sample()
    before = detect(candles, pivots).active_items[0].structure_id
    for c in candles:
        for key in ("open", "high", "low", "close"):
            setattr(c, key, getattr(c, key).quantize(Decimal("0.0000")))
    assert detect(candles, pivots).active_items[0].structure_id == before


def test_unknown_swing_has_no_vote_and_does_not_establish_a_price_range():
    absent = detect([]).score
    classic = ScoreBundle(
        system="classic",
        direction="neutral",
        direction_score=0,
        confidence=0,
        quality=0,
        freshness=0,
    )
    profile = ScoreBundle(
        system="profile",
        direction="neutral",
        direction_score=0,
        confidence=0.8,
        quality=0.8,
        freshness=1,
        metadata={"balance_score": 0.9},
    )
    inputs = {"swing": absent, "classic": classic, "profile": profile}
    frozen = deepcopy(inputs)
    fusion = StructureFusionEngine(ScoringConfig()).fuse("4h", inputs)
    assert fusion.regime == "unknown"
    assert fusion.weights["swing"] == fusion.contribution_breakdown["swing"] == 0
    assert fusion.weights["profile"] < 1
    assert absent.top_reasons[0] not in fusion.primary_drivers
    assert inputs == frozen


@pytest.mark.parametrize("missing_rows", [False, True])
async def test_prior_profile_only_detector_version_is_lkg_and_not_promoted_by_fresh_ttl(
    missing_rows, monkeypatch
):
    from unittest.mock import AsyncMock

    from test_classic_geometry_contract import candle_reads

    from app.services.structure import snapshot_service
    from app.services.structure.common import STRUCTURE_DETECTOR_VERSION
    from app.services.structure.profile_math import PROFILE_FORMULA_VERSION
    from app.services.structure.snapshot_service import StructureSnapshotService

    candles = candle_reads("rectangle_range")
    service = StructureSnapshotService(None)
    bundle = service._build_bundle_from_candles(
        "hype-usdt-perp", "4h", candles, cache_state="fresh", include_geometry=True
    )
    bundle.snapshot.detector_version = f"{STRUCTURE_DETECTOR_VERSION}:{PROFILE_FORMULA_VERSION}"
    original = bundle.snapshot.model_dump(mode="json")
    monkeypatch.setattr(snapshot_service, "cache_status", lambda _: "fresh")
    service._load_candles = AsyncMock(return_value=[] if missing_rows else candles)
    service._get_cached_bundle = AsyncMock(
        return_value=SimpleNamespace(payload_json=bundle.model_dump(mode="json"))
    )
    actual = await service.get_bundle("hype-usdt-perp", "4h")
    assert actual.is_stale and actual.cache_state == "stale"
    assert actual.snapshot.model_dump(mode="json") == original


@pytest.mark.parametrize(
    "opened,expected",
    [("2024-02-01", "2024-03-01"), ("2026-12-01", "2027-01-01"), ("2026-04-01", "2026-05-01")],
)
def test_calendar_month_close_is_not_a_fixed_thirty_days(opened, expected):
    from app.services.structure.swing_math import candle_close_at

    stamp = datetime.fromisoformat(opened).replace(tzinfo=UTC)
    assert candle_close_at(stamp, "30d") == datetime.fromisoformat(expected).replace(tzinfo=UTC)


def test_monthly_sequence_can_be_contiguous_across_variable_month_lengths():
    candles, pivots = sample()
    for i, c in enumerate(candles):
        c.ts_open = datetime(2023 + i // 12, 1 + i % 12, 1, tzinfo=UTC)
    for p in pivots:
        p.ts = candles[p.index].ts_open
    assert measure(candles, pivots, "30d")["availability"] == "ready"


def closed_rows():
    from app.schemas.market import CandleRead

    rows, _ = sample(n=100)
    cutoff = datetime(2026, 10, 21, 12, tzinfo=UTC)
    return [
        CandleRead(
            candle_id=i,
            instrument_id="hype-usdt-perp",
            timeframe="4h",
            source="closed-fixture",
            **{**vars(c), "ts_open": cutoff - timedelta(hours=4 * (len(rows) - i))},
        )
        for i, c in enumerate(rows)
    ]


def freeze_reference_clock(monkeypatch, minutes=30):
    from app.services.structure import snapshot_service

    stamp = datetime(2026, 10, 21, 12, tzinfo=UTC) + timedelta(minutes=minutes)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp if tz is None else stamp.astimezone(tz)

    monkeypatch.setattr(snapshot_service, "datetime", Clock)
    return stamp


def test_open_or_future_extreme_candle_cannot_change_published_closed_structure(monkeypatch):
    from app.services.structure.snapshot_service import StructureSnapshotService

    freeze_reference_clock(monkeypatch)
    rows = closed_rows()
    service = StructureSnapshotService(None)
    expected = service._build_bundle_from_candles(
        "hype-usdt-perp", "4h", rows, cache_state="fresh", include_geometry=True
    )
    opened = rows[-1].model_copy(
        update={
            "ts_open": datetime(2026, 10, 21, 12, tzinfo=UTC),
            "close": Decimal(999999),
            "high": Decimal(999999),
        }
    )
    future = opened.model_copy(update={"ts_open": datetime(2026, 10, 21, 16, tzinfo=UTC)})
    actual = service._build_bundle_from_candles(
        "hype-usdt-perp", "4h", [*rows, opened, future], cache_state="fresh", include_geometry=True
    )
    assert actual.candles == expected.candles == rows
    assert [s.model_dump(exclude={"generated_at"}) for s in actual.snapshot.systems] == [
        s.model_dump(exclude={"generated_at"}) for s in expected.snapshot.systems
    ]
    assert actual.snapshot.classic_patterns == expected.snapshot.classic_patterns


@pytest.mark.parametrize(
    "offset,remaining",
    [(timedelta(microseconds=-1), 0), (timedelta(0), 1), (timedelta(microseconds=1), 1)],
)
def test_exact_close_boundary_never_uses_a_still_forming_bar(offset, remaining):
    from app.services.structure.snapshot_service import _closed_candles

    candle = closed_rows()[-1]
    cutoff = candle.ts_open + timedelta(hours=4)
    assert len(_closed_candles([candle], "4h", as_of=cutoff + offset)) == remaining


@pytest.mark.parametrize("path", ["readonly", "refresh", "provider_failure"])
async def test_source_read_and_refresh_crop_forming_bar_and_preserve_requested_closed_count(
    monkeypatch, path
):
    from unittest.mock import AsyncMock

    from app.services.structure.snapshot_service import StructureSnapshotService

    freeze_reference_clock(monkeypatch)
    rows = closed_rows()[-30:]
    opened = rows[-1].model_copy(update={"ts_open": rows[-1].ts_open + timedelta(hours=4)})
    repository = SimpleNamespace(list_candles=AsyncMock(return_value=[*rows, opened]))
    service = StructureSnapshotService(repository)
    service.market_data.get_bundle = AsyncMock(
        side_effect=RuntimeError("provider unavailable") if path == "provider_failure" else None,
        return_value={"candles": [*rows, opened]},
    )
    actual = await service._load_candles(
        "hype-usdt-perp", "4h", 30, force_refresh=path != "readonly"
    )
    assert actual == rows and len(actual) == 30
    if path == "readonly":
        service.market_data.get_bundle.assert_not_awaited()
        # 2026-11-21：结构快照只采信可核验收盘（verified_only=True），
        # 未收盘/未确认的最后一根不再进窗口，因此这里钉住该口径。
        repository.list_candles.assert_awaited_once_with(
            "hype-usdt-perp", "4h", 31, verified_only=True
        )


def test_only_forming_input_has_no_published_market_snapshot(monkeypatch):
    from app.services.structure.snapshot_service import StructureSnapshotService

    freeze_reference_clock(monkeypatch)
    opened = closed_rows()[-1].model_copy(
        update={"ts_open": datetime(2026, 10, 21, 12, tzinfo=UTC)}
    )
    result = StructureSnapshotService(None)._build_bundle_from_candles(
        "hype-usdt-perp", "4h", [opened], cache_state="fresh", include_geometry=True
    )
    assert result.snapshot is None and result.candles == result.events == result.alerts == []
    assert result.cache_state == "missing"


def test_freshness_compares_close_clock_instead_of_open_clock(monkeypatch):
    from app.services.structure.snapshot_service import StructureSnapshotService

    freeze_reference_clock(monkeypatch)
    state = StructureSnapshotService(None)._freshness_fields("4h", closed_rows())
    assert state["freshness_state"] == "fresh" and state["freshness_lag_seconds"] == 1800


async def test_forming_local_bar_does_not_mark_published_closed_snapshot_as_outdated(monkeypatch):
    from unittest.mock import AsyncMock

    from app.services.structure import snapshot_service
    from app.services.structure.snapshot_service import StructureSnapshotService

    freeze_reference_clock(monkeypatch)
    rows = closed_rows()
    opened = rows[-1].model_copy(update={"ts_open": rows[-1].ts_open + timedelta(hours=4)})
    repository = SimpleNamespace(list_candles=AsyncMock(return_value=[*rows, opened]))
    service = StructureSnapshotService(repository)
    published = service._build_bundle_from_candles(
        "hype-usdt-perp", "4h", rows, cache_state="fresh", include_geometry=True
    )
    frozen = published.snapshot.model_dump(mode="json")
    service._get_cached_bundle = AsyncMock(
        return_value=SimpleNamespace(payload_json=published.model_dump(mode="json"))
    )
    monkeypatch.setattr(snapshot_service, "cache_status", lambda _: "fresh")
    actual = await service.get_bundle("hype-usdt-perp", "4h")
    assert not actual.is_stale and actual.cache_state in {"fresh", "ready"}
    assert actual.snapshot.model_dump(mode="json") == frozen
    assert actual.candles == rows
