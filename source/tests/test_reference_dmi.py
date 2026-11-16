"""Reference DMI calibration, cache compatibility and undefined-value boundaries."""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from test_analysis_evidence_read import evidence_db as evidence_db
from test_analysis_evidence_read import seed_candles
from test_research_indicator_context import sample

from app.db.models.market import IndicatorDefinition, IndicatorObservation, PageSnapshotCache
from app.quant.directional import DMI_FORMULA_VERSION, directional_series
from app.quant.indicators import BBANDS_FORMULA_VERSION, IndicatorSeriesResult, adx_wilder_series
from app.repositories.market_repository import MarketRepository
from app.schemas.market import CandleRead
from app.services import computed_dataset_cache as cache_module
from app.services.analysis_bundle import (
    AnalysisBundleService,
    _compute_payload_mode,
    _extract_latest_adx,
    limit_for_view_window,
)
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.page_snapshot_cache import analysis_cache_key
from app.services.research_indicator_context import indicator_context_frame
from app.services.strategy_signal.snapshot_builder import _build_trend_score


@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize("count", [14, 15, 27, 28, 60])
def test_actual_pair_seed_and_maturity(direction, count):
    values = [Decimal(100 + direction * i) for i in range(count)]
    result = adx_wilder_series(values, values, values)
    assert (result["plus_di"].current_value is not None) == (count >= 15)
    assert (result["adx"].current_value is not None) == (count >= 28)
    assert result["adx"].lookback_ready == (count >= 28)
    if count >= 28:
        assert result["adx"].current_value == 100
        assert result["plus_di"].current_value == (100 if direction > 0 else 0)
        assert result["minus_di"].current_value == (100 if direction < 0 else 0)


@pytest.mark.parametrize("scale", [Decimal("0.000001"), Decimal(1), Decimal("1000000")])
@pytest.mark.parametrize("shape", ["mixed", "flat", "zero_range", "outside"])
def test_backend_matches_accepted_canonical_decimal_at_both_endpoints(scale, shape):
    values = [Decimal(100 + (i * i % 17)) * scale for i in range(60)]
    if shape != "mixed":
        values = [100 * scale] * 60
    wick = (
        [Decimal(i + 1) * scale for i in range(60)]
        if shape == "outside"
        else (Decimal(0) if shape == "zero_range" else 3 * scale)
    )
    snap, history = sample(values, wick=wick)
    canonical = indicator_context_frame(snap, history)
    result = directional_series(
        [bar.high for bar in history.candles],
        [bar.low for bar in history.candles],
        [bar.close for bar in history.candles],
    )
    for index, point in ((-1, canonical.current), (-2, canonical.previous)):
        for key in result:
            assert result[key][index] == getattr(point.dmi, key)


def test_current_slot_is_never_backfilled_and_real_zero_is_preserved():
    assert IndicatorSeriesResult([Decimal(30), None], 14, True, False).current_value is None
    assert IndicatorSeriesResult([], 14, False, True).current_value is None
    assert IndicatorSeriesResult([Decimal(0)], 14, True, False).current_value == 0
    assert _extract_latest_adx([30, None]) is None
    assert _extract_latest_adx([0]) == 0
    assert IndicatorMonitoringService._technical_state("adx_14", None) == "unavailable"
    assert IndicatorMonitoringService._technical_state("adx_14", Decimal(0)) == "weak_trend"


@pytest.mark.parametrize("bad", [None, "bad", float("nan"), float("inf"), -1, 101])
def test_invalid_current_strength_is_unavailable(bad):
    assert _extract_latest_adx([30, bad]) is None


@pytest.mark.parametrize("window", [0, -1, True, 1.5])
def test_invalid_period_is_rejected(window):
    with pytest.raises(ValueError, match="dmi_period_invalid"):
        directional_series([], [], [], window)


def test_bad_input_length_and_nonfinite_values_are_rejected():
    with pytest.raises(ValueError, match="dmi_length_mismatch"):
        directional_series([Decimal(1)], [], [])
    with pytest.raises(ValueError, match="dmi_nonfinite_input"):
        directional_series([Decimal("NaN")], [Decimal(1)], [Decimal(1)])


@pytest.mark.parametrize("scale", ["0.000001", "1", "1000000"])
def test_javascript_display_matches_backend_with_null_prefix(scale):
    factor = Decimal(scale)
    close = [(Decimal(100) + Decimal(i * i % 17)) * factor for i in range(60)]
    high, low = [v + 3 * factor for v in close], [v - 3 * factor for v in close]
    module = (Path(__file__).resolve().parents[1] / "app/static/pages/analysisDmi.js").as_uri()
    payload = [[float(v) for v in seq] for seq in (high, low, close)]
    script = (
        f"import {{calculateDmi}} from {json.dumps(module)};"
        f"console.log(JSON.stringify(calculateDmi(...{json.dumps(payload)})));"
    )
    output = subprocess.run(
        ["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True
    )
    actual = json.loads(output.stdout)
    expected = directional_series(high, low, close)
    for js, py in (("adxValues", "adx"), ("plusDi", "plus_di"), ("minusDi", "minus_di")):
        for a, e in zip(actual[js], expected[py], strict=True):
            if e is None:
                assert a is None
            else:
                assert a == pytest.approx(float(e), abs=1e-9)


def test_missing_adx_does_not_make_mode_or_reinforce_direction():
    payload = {
        "instrument_id": "btc-usdt-perp",
        "timeframe": "4h",
        "secondary_indicator_series": {"adx_14": [30, None]},
    }
    assert _compute_payload_mode(payload)[0] is None
    payload["final_decision"] = {"chip_regime": "trend"}
    assert _compute_payload_mode(payload)[0] == "trend"
    indicators = {"ema_20": 110, "ema_50": 105, "ema_200": 100}
    assert _build_trend_score(indicators) == _build_trend_score({**indicators, "adx_14": 20})
    assert _build_trend_score({**indicators, "adx_14": 30})[0] > _build_trend_score(indicators)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", [None, "old-formula", DMI_FORMULA_VERSION])
async def test_database_secondary_cache_requires_formula_marker(marker):
    cache_module._INDICATOR_SERIES_CACHE.clear()
    old = {"adx_14": [67] * 40, "_currency_codec": cache_module.CURRENCY_SERIES_CODEC}
    old.update({name: ["1"] * 40 for name in cache_module.CURRENCY_SERIES_FIELDS["secondary"]})
    if marker:
        old["_dmi_formula"] = marker
    if marker == DMI_FORMULA_VERSION:
        old["_bbands_formula"] = BBANDS_FORMULA_VERSION
    repository = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(
            return_value=SimpleNamespace(payload_json=old, cache_state="fresh")
        ),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    candles = [
        {
            "ts_open": datetime(2026, 10, 1, tzinfo=UTC) + timedelta(hours=i),
            "high": Decimal(102 + i),
            "low": Decimal(100 + i),
            "close": Decimal(101 + i),
            "volume": Decimal(100),
        }
        for i in range(40)
    ]
    result = await cache_module.ComputedDatasetCacheService(
        repository
    ).get_or_build_indicator_series(
        instrument_id="dmi-test", timeframe="4h", candles=candles, indicator_group="secondary"
    )
    assert DMI_FORMULA_VERSION in repository.get_computed_dataset_cache.call_args.args[0]
    assert result["_dmi_formula"] == DMI_FORMULA_VERSION
    if marker == DMI_FORMULA_VERSION:
        repository.upsert_computed_dataset_cache.assert_not_awaited()
        assert result["adx_14"][-1] == 67
    else:
        repository.upsert_computed_dataset_cache.assert_awaited_once()
        assert result["adx_14"][-1] == 100


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [False, True])
async def test_fresh_ttl_cannot_promote_old_math_and_lkg_is_retained(evidence_db, current):
    iid = "eth-usdt-perp"
    await seed_candles(evidence_db, 5)
    key = analysis_cache_key(iid, "4h", limit_for_view_window("4h"))
    async with evidence_db.writer_session() as session:
        candles = [
            CandleRead.model_validate(row).model_dump(mode="json")
            for row in await MarketRepository(session).list_candles(iid, "4h", 5)
        ]
        from closed_reference_fixture import closed_reference_payload

        from app.services.closed_candles import output_hash

        payload = closed_reference_payload(candles)
        payload["final_decision"] = {"direction_score": 30}
        secondary = payload["secondary_indicator_series"]
        if not current:
            secondary.pop("_dmi_formula")
            for group in (payload["core_indicator_series"], secondary):
                for marker in ("_values_hash", "_input_hash", "_input_contract", "_numeric_codec"):
                    group.pop(marker, None)
            payload.pop("_closed_input")
            payload.pop("publication_id")
        payload["_series_hash"] = output_hash(payload["core_indicator_series"], secondary)
        session.add(
            PageSnapshotCache(
                cache_key=key,
                page_type="analysis",
                instrument_id=iid,
                timeframe="4h",
                payload_json=payload,
                status="ready",
                cache_state="fresh",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
    async with evidence_db.session() as session:
        bundle = await AnalysisBundleService(MarketRepository(session)).get_bundle(iid, "4h")
        assert bundle.data_origin == "snapshot" and bundle.final_decision == {"direction_score": 30}
        assert bundle.decision_state == ("ready" if current else "pending")
        assert bundle.indicator_formula_version == (DMI_FORMULA_VERSION if current else None)
        if not current:
            assert bundle.cache_state == "stale" and bundle.mode is None
        assert (await MarketRepository(session).get_page_snapshot_cache(key)).payload_json[
            "secondary_indicator_series"
        ] == secondary


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["flat", "zero_range", "trend"])
async def test_monitoring_writes_versioned_current_value_and_retains_original(
    evidence_db, monkeypatch, shape
):
    async with evidence_db.writer_session() as session:
        definition = IndicatorDefinition(
            indicator_key="adx_14",
            display_name="ADX",
            category="technical",
            family="trend",
            source_provider="gateio",
            source_kind="candles",
            calc_engine="python",
        )
        session.add(definition)
        await session.flush()
        repository = MarketRepository(session)
        service = IndicatorMonitoringService(repository)
        when = datetime(2026, 10, 1, tzinfo=UTC)
        policy = SimpleNamespace(instrument_id="eth-usdt-perp", timeframe="4h")
        candles = [
            SimpleNamespace(
                ts_open=when + timedelta(hours=4 * i),
                high=Decimal(100 + i if shape == "trend" else 100),
                low=Decimal(100 + i if shape == "trend" else 99 if shape == "flat" else 100),
                close=Decimal(100 + i if shape == "trend" else 100),
                volume=Decimal(100),
            )
            for i in range(40)
        ]
        monkeypatch.setattr(service, "_cached_candles", AsyncMock(return_value=candles))
        old = await service._persist_observation(
            definition=definition,
            run_id="old",
            instrument_id=policy.instrument_id,
            timeframe="4h",
            observation_ts=candles[-1].ts_open,
            value_num=Decimal(67),
            value_json={"old": True},
            signal_state="strong_trend",
            source_provider="gateio",
            source_ref="candles",
            source_granularity="4h",
        )
        original = (old.observation_id, old.value_num, dict(old.value_json), old.run_id)
        current = (await service._sync_technical_definition(definition, policy, "new"))[0]
        assert current.observation_id != old.observation_id
        assert (
            await repository.latest_observation(
                "adx_14", instrument_id=policy.instrument_id, timeframe="4h"
            )
        ).observation_id == current.observation_id
        assert (
            await repository.list_latest_observations_by_key(
                instrument_id=policy.instrument_id, timeframe="4h"
            )
        )[0].observation_id == current.observation_id
        assert (
            await repository.list_indicator_observations(
                "adx_14", instrument_id=policy.instrument_id, timeframe="4h"
            )
        )[0].observation_id == current.observation_id
        assert current.value_json["formula_version"] == DMI_FORMULA_VERSION
        assert len(current.value_json["input_hash"]) == 64
        assert current.value_num == (
            None if shape == "zero_range" else Decimal(0) if shape == "flat" else Decimal(100)
        )
        assert current.signal_state == (
            "unavailable"
            if shape == "zero_range"
            else "weak_trend"
            if shape == "flat"
            else "strong_trend"
        )
        again = (await service._sync_technical_definition(definition, policy, "repeat"))[0]
        assert again.observation_id == current.observation_id and again.run_id == "new"
        assert (old.observation_id, old.value_num, old.value_json, old.run_id) == original
        with pytest.raises(ValueError, match="immutable_dmi_observation_conflict"):
            await service._persist_observation(
                definition=definition,
                run_id="conflict",
                instrument_id=policy.instrument_id,
                timeframe="4h",
                observation_ts=candles[-1].ts_open,
                value_num=(current.value_num or Decimal(0)) + 1,
                value_json=dict(current.value_json),
                signal_state="strong_trend",
                source_provider="gateio",
                source_ref="candles",
                source_granularity="4h",
            )
        # Same close time but corrected input appends; never relabel an old run.
        candles[-1].high += Decimal(1)
        revised = (await service._sync_technical_definition(definition, policy, "revised"))[0]
        assert revised.observation_id not in {old.observation_id, current.observation_id}
        rows = (await session.scalars(select(IndicatorObservation))).all()
        assert len(rows) == 3
        assert current.value_json["input_hash"] != revised.value_json["input_hash"]
        assert (
            await repository.latest_observation(
                "adx_14", instrument_id=policy.instrument_id, timeframe="4h"
            )
        ).observation_id == revised.observation_id
        ordered = await repository.list_indicator_observations(
            "adx_14", instrument_id=policy.instrument_id, timeframe="4h"
        )
        assert [row.observation_id for row in ordered] == [
            revised.observation_id,
            current.observation_id,
            old.observation_id,
        ]
        # Late arrival of an older bar cannot displace the newest bar merely
        # because its recorded-at timestamp is later.
        backfill = await service._persist_observation(
            definition=definition,
            run_id="late-backfill",
            instrument_id=policy.instrument_id,
            timeframe="4h",
            observation_ts=candles[-1].ts_open - timedelta(hours=4),
            value_num=Decimal(13),
            signal_state="weak_trend",
            value_json={
                "observation_contract": "dmi-immutable-v1",
                "formula_version": DMI_FORMULA_VERSION,
                "input_hash": "b" * 64,
            },
            source_provider="gateio",
            source_ref="candles",
            source_granularity="4h",
        )
        assert backfill.observation_id != revised.observation_id
        assert (
            await repository.latest_observation(
                "adx_14", instrument_id=policy.instrument_id, timeframe="4h"
            )
        ).observation_id == revised.observation_id
        assert (
            await repository.list_latest_observations_by_key(
                instrument_id=policy.instrument_id, timeframe="4h"
            )
        )[0].observation_id == revised.observation_id
