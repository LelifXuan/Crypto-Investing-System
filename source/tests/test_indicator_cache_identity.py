"""Equal bar timestamps do not imply equal indicator inputs."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.services import computed_dataset_cache as module


def candles():
    return [
        {
            "ts_open": datetime(2026, 10, 1, tzinfo=UTC) + timedelta(hours=i),
            "high": Decimal(102 + i),
            "low": Decimal(99 + i),
            "close": Decimal(100 + i),
            "volume": Decimal(1000 + i),
        }
        for i in range(80)
    ]


@pytest.mark.asyncio
async def test_series_cache_tracks_window_and_same_bar_price_corrections():
    module._INDICATOR_SERIES_CACHE.clear()
    repo = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(return_value=None),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    service = module.ComputedDatasetCacheService(repo)
    source = candles()

    async def calculate(rows):
        return await service.get_or_build_indicator_series(
            instrument_id="cache-test", timeframe="1h", candles=rows, indicator_group="core"
        )

    first = await calculate(source)
    short = await calculate(source[-60:])
    revised = deepcopy(source)
    revised[-1]["close"] += Decimal(3)
    corrected = await calculate(revised)
    assert len(first["ema_20"]) == 80
    assert len(short["ema_20"]) == 60
    assert first["ema_20"][-1] != corrected["ema_20"][-1]
    assert (
        len(
            {
                call.kwargs["cache_key"]
                for call in repo.upsert_computed_dataset_cache.await_args_list
            }
        )
        == 3
    )
    first["ema_20"][-1] = -999
    assert (await calculate(source))["ema_20"][-1] != -999
    assert repo.upsert_computed_dataset_cache.await_count == 3


@pytest.mark.asyncio
async def test_indicator_memory_cache_is_scoped_to_database(monkeypatch):
    module._INDICATOR_SERIES_CACHE.clear()
    for name in ("db-a", "db-b"):
        monkeypatch.setattr(settings, "database_url", name)
        repo = SimpleNamespace(
            get_computed_dataset_cache=AsyncMock(return_value=None),
            upsert_computed_dataset_cache=AsyncMock(),
        )
        await module.ComputedDatasetCacheService(repo).get_or_build_indicator_series(
            instrument_id="cache-test", timeframe="1h", candles=candles(), indicator_group="core"
        )
        repo.upsert_computed_dataset_cache.assert_awaited_once()
