"""Bollinger calculations stay decimal and preserve undefined boundaries."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from test_analysis_evidence_read import evidence_db as evidence_db
from test_analysis_evidence_read import seed_candles

from app.db.models.market import IndicatorDefinition, IndicatorObservation, IndicatorValue
from app.quant.directional import DMI_FORMULA_VERSION
from app.quant.indicators import BBANDS_FORMULA_VERSION, BBANDS_WORKING_PRECISION, bbands_series
from app.repositories.market_repository import MarketRepository
from app.services import computed_dataset_cache as cache_module
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.indicators import IndicatorService


def test_bbands_avoids_binary_float_overflow_and_keeps_decimal_values():
    values = [Decimal("1e200"), Decimal("2e200")]
    result = bbands_series(values, window=2, stddev=Decimal(2))
    assert result.middle.current_value == Decimal("1.5e200")
    assert result.upper.current_value == Decimal("2.5e200")
    assert result.lower.current_value == Decimal("0.5e200")
    assert result.percent_b.current_value == Decimal("0.75")


def test_bbands_flat_window_has_zero_width_and_undefined_percent_b():
    result = bbands_series([Decimal("100")] * 20)
    assert result.bandwidth.current_value == 0
    assert result.percent_b.current_value is None


def test_bbands_standard_deviation_matches_decimal_reference():
    result = bbands_series([Decimal("1"), Decimal("2"), Decimal("3")], window=3)
    with localcontext() as context:
        context.prec = BBANDS_WORKING_PRECISION
        expected = Decimal(2) + Decimal(2) * (Decimal(2) / Decimal(3)).sqrt()
    assert result.upper.current_value == expected


def test_bbands_preserves_large_price_tick_and_ignores_ambient_precision():
    values = [
        Decimal("12345678901234567890.123456789012345678"),
        Decimal("12345678901234567890.123456789012345680"),
    ]
    with localcontext() as context:
        context.prec = 8
        result = bbands_series(values, window=2)
    assert result.middle.current_value == Decimal("12345678901234567890.123456789012345679")
    assert result.upper.current_value == Decimal("12345678901234567890.123456789012345681")
    assert result.lower.current_value == Decimal("12345678901234567890.123456789012345677")


def test_bbands_zero_mean_has_no_defined_width_or_percent_b():
    result = bbands_series([Decimal(0)] * 20)
    assert result.bandwidth.current_value is None
    assert result.percent_b.current_value is None


def test_compatibility_helpers_do_not_fabricate_undefined_values():
    monitoring = IndicatorMonitoringService(None)
    assert monitoring._bbands([Decimal(100)] * 20) == (
        Decimal(100),
        Decimal(100),
        Decimal(100),
        Decimal(0),
        None,
    )
    indicators = IndicatorService(None)
    assert indicators.bollinger_bands([Decimal(100)] * 3, 20, Decimal(2)) == (None, None, None)


@pytest.mark.parametrize("window", [0, -1, 1.5, True])
def test_bbands_rejects_invalid_window(window):
    with pytest.raises(ValueError, match="bbands_window_invalid"):
        bbands_series([Decimal(1)], window=window)


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", [None, "old-formula", BBANDS_FORMULA_VERSION])
async def test_secondary_cache_uses_bbands_formula_version(marker):
    cache_module._INDICATOR_SERIES_CACHE.clear()
    old = {
        "adx_14": [67] * 40,
        "_dmi_formula": DMI_FORMULA_VERSION,
        "_currency_codec": cache_module.CURRENCY_SERIES_CODEC,
    }
    old.update({name: ["1"] * 40 for name in cache_module.CURRENCY_SERIES_FIELDS["secondary"]})
    if marker:
        old["_bbands_formula"] = marker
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
        instrument_id="bbands-test", timeframe="4h", candles=candles, indicator_group="secondary"
    )
    assert BBANDS_FORMULA_VERSION in repository.get_computed_dataset_cache.call_args.args[0]
    assert result["_bbands_formula"] == BBANDS_FORMULA_VERSION
    if marker == BBANDS_FORMULA_VERSION:
        repository.upsert_computed_dataset_cache.assert_not_awaited()
    else:
        repository.upsert_computed_dataset_cache.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [10, 40])
async def test_monitoring_appends_versioned_observations_and_preserves_history(
    evidence_db, monkeypatch, count
):
    async with evidence_db.writer_session() as session:
        definition = IndicatorDefinition(
            indicator_key="bbands_20_2",
            display_name="Bollinger Bands",
            category="technical",
            family="volatility",
            source_provider="gateio",
            source_kind="candles",
            calc_engine="python",
        )
        session.add(definition)
        await session.flush()
        repository = MarketRepository(session)
        service = IndicatorMonitoringService(repository)
        start = datetime(2026, 10, 1, tzinfo=UTC)
        policy = SimpleNamespace(instrument_id="eth-usdt-perp", timeframe="4h")
        candles = [
            SimpleNamespace(
                ts_open=start + timedelta(hours=4 * i),
                high=Decimal(101),
                low=Decimal(99),
                close=Decimal(100),
                volume=Decimal(100),
            )
            for i in range(count)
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
            signal_state="normal",
            source_provider="gateio",
            source_ref="candles",
            source_granularity="4h",
        )
        original = (old.observation_id, old.value_num, dict(old.value_json), old.run_id)
        current = (await service._sync_technical_definition(definition, policy, "new"))[0]
        assert current.observation_id != old.observation_id
        assert current.value_json["formula_version"] == BBANDS_FORMULA_VERSION
        assert len(current.value_json["input_hash"]) == 64
        assert current.value_num == (Decimal(100) if count == 40 else None)
        assert current.value_json["percent_b"] is None
        assert current.value_json["bandwidth"] == ("0" if count == 40 else None)
        assert current.value_json["availability"] == ("ready" if count == 40 else "unavailable")
        again = (await service._sync_technical_definition(definition, policy, "repeat"))[0]
        assert again.observation_id == current.observation_id and again.run_id == "new"
        assert (old.observation_id, old.value_num, old.value_json, old.run_id) == original
        with pytest.raises(ValueError, match="immutable_bbands_observation_conflict"):
            await service._persist_observation(
                definition=definition,
                run_id="conflict",
                instrument_id=policy.instrument_id,
                timeframe="4h",
                observation_ts=candles[-1].ts_open,
                value_num=(current.value_num or Decimal(0)) + 1,
                value_json=dict(current.value_json),
                signal_state="normal",
                source_provider="gateio",
                source_ref="candles",
                source_granularity="4h",
            )
        candles[-1].close = Decimal(101)
        revised = (await service._sync_technical_definition(definition, policy, "revised"))[0]
        assert revised.observation_id not in {old.observation_id, current.observation_id}
        assert current.value_json["input_hash"] != revised.value_json["input_hash"]
        rows = (await session.scalars(select(IndicatorObservation))).all()
        assert len(rows) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [10, 40])
async def test_indicator_api_persists_bbands_version_and_undefined_values(evidence_db, count):
    await seed_candles(evidence_db, count)
    async with evidence_db.writer_session() as session:
        service = IndicatorService(MarketRepository(session))
        arguments = {
            "instrument_id": "eth-usdt-perp",
            "timeframe": "4h",
            "source_preference": "local",
            **service.default_parameters(),
        }
        values = await service.calculate_all(**arguments)
        band = next(value for value in values if value.indicator_name == "BBANDS")
        assert band.value_json["formula_version"] == BBANDS_FORMULA_VERSION
        assert len(band.value_json["input_hash"]) == 64
        assert (band.value_json["middle"] is None) == (count < 20)
        assert (band.value_json["percent_b"] is None) == (count < 20)
        again = await service.calculate_all(**arguments)
        repeated = next(value for value in again if value.indicator_name == "BBANDS")
        assert repeated.indicator_value_id == band.indicator_value_id
        rows = (await session.scalars(select(IndicatorValue))).all()
        assert len(rows) == 4
