"""Price and quantity indicator series must not be stored as binary floats."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from test_analysis_evidence_read import evidence_db as evidence_db
from test_analysis_evidence_read import seed_candles

from app.db.models.market import ComputedDatasetCache
from app.quant.indicators import ema_series
from app.repositories.market_repository import MarketRepository
from app.services import computed_dataset_cache as cache_module

CORE_AMOUNT_SERIES = (
    "ema_12",
    "ema_20",
    "ema_30",
    "ema_50",
    "ema_60",
    "ema_90",
    "ema_120",
    "ema_200",
    "macd_line",
    "macd_signal",
    "macd_hist",
    "atr_14",
)
SECONDARY_AMOUNT_SERIES = (
    "bbands_upper",
    "bbands_middle",
    "bbands_lower",
    "obv",
    "obv_change_5",
    "vwap_50",
    "vwap_100",
    "vwap_short",
    "vwap_long",
    "volume",
)


@pytest.mark.asyncio
async def test_committed_indicator_caches_keep_currency_and_quantity_as_decimal_text(evidence_db):
    await seed_candles(evidence_db, 240)
    cache_module._INDICATOR_SERIES_CACHE.clear()
    async with evidence_db.writer_session() as session:
        repo = MarketRepository(session)
        candles = await repo.list_candles("eth-usdt-perp", "4h", limit=240)
        service = cache_module.ComputedDatasetCacheService(repo)
        for group in ("core", "secondary"):
            await service.get_or_build_indicator_series(
                instrument_id="eth-usdt-perp",
                timeframe="4h",
                candles=candles,
                indicator_group=group,
            )
    async with evidence_db.session() as session:
        rows = (await session.scalars(select(ComputedDatasetCache))).all()
        by_group = {row.dataset_type: row.payload_json for row in rows}
    for group, names in (("core", CORE_AMOUNT_SERIES), ("secondary", SECONDARY_AMOUNT_SERIES)):
        data = by_group[f"indicator_series_{group}"]
        assert data["_currency_codec"] == cache_module.CURRENCY_SERIES_CODEC
        for name in names:
            present = [value for value in data[name] if value is not None]
            assert present, name
            assert all(isinstance(value, str) for value in present), name


def test_currency_series_preserves_more_than_binary_float_precision():
    start = Decimal("1234567890.123456789012345678")
    rows = [
        {
            "close": start + Decimal(index),
            "high": start + Decimal(index) + 1,
            "low": start + Decimal(index) - 1,
            "volume": Decimal("123.123456789012345678"),
        }
        for index in range(120)
    ]
    result = cache_module.ComputedDatasetCacheService(None)._build_indicator_series(rows, "core")
    expected = ema_series([row["close"] for row in rows], 12).current_value
    assert Decimal(result["ema_12"][-1]) == expected
    assert Decimal(str(float(result["ema_12"][-1]))) != expected


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["core", "secondary"])
async def test_old_float_cache_is_rebuilt_with_versioned_decimal_codec(group):
    cache_module._INDICATOR_SERIES_CACHE.clear()
    repository = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(
            return_value=SimpleNamespace(payload_json={"ema_12": [1.5]}, cache_state="fresh")
        ),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    candles = [
        {
            "ts_open": datetime(2026, 10, 1, tzinfo=UTC) + timedelta(hours=index),
            "high": Decimal(index + 102),
            "low": Decimal(index + 100),
            "close": Decimal(index + 101),
            "volume": Decimal("0.123456789012345678"),
        }
        for index in range(40)
    ]
    result = await cache_module.ComputedDatasetCacheService(
        repository
    ).get_or_build_indicator_series(
        instrument_id="currency-codec-test", timeframe="4h", candles=candles, indicator_group=group
    )
    assert (
        cache_module.CURRENCY_SERIES_CODEC
        in repository.get_computed_dataset_cache.call_args.args[0]
    )
    assert result["_currency_codec"] == cache_module.CURRENCY_SERIES_CODEC
    repository.upsert_computed_dataset_cache.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", ["float", "nonfinite", "truncated"])
async def test_matching_codec_marker_does_not_hide_corrupt_currency_data(defect):
    cache_module._INDICATOR_SERIES_CACHE.clear()
    candles = [
        {
            "ts_open": datetime(2026, 10, 1, tzinfo=UTC) + timedelta(hours=index),
            "high": Decimal(index + 102),
            "low": Decimal(index + 100),
            "close": Decimal(index + 101),
            "volume": Decimal(10),
        }
        for index in range(40)
    ]
    builder = cache_module.ComputedDatasetCacheService(None)
    payload = builder._build_indicator_series(candles, "secondary")
    if defect == "float":
        payload["bbands_upper"][-1] = 1.5
    elif defect == "nonfinite":
        payload["bbands_upper"][-1] = "NaN"
    else:
        payload["bbands_upper"].pop()
    repository = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(
            return_value=SimpleNamespace(payload_json=payload, cache_state="fresh")
        ),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    rebuilt = await cache_module.ComputedDatasetCacheService(
        repository
    ).get_or_build_indicator_series(
        instrument_id="bad-currency-cache",
        timeframe="4h",
        candles=candles,
        indicator_group="secondary",
    )
    repository.upsert_computed_dataset_cache.assert_awaited_once()
    assert isinstance(rebuilt["bbands_upper"][-1], str)
    assert Decimal(rebuilt["bbands_upper"][-1]).is_finite()
    assert len(rebuilt["bbands_upper"]) == len(candles)
