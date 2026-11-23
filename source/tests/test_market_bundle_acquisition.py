"""Provider acquisition must be explicit, including short/empty local history."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.market_data_bundle import MarketDataBundleService


@pytest.mark.parametrize("count", [0, 5, 180])
@pytest.mark.parametrize("refresh", [False, True])
async def test_partial_local_windows_do_not_implicitly_fetch_or_write_market_facts(count, refresh):
    rows = [
        SimpleNamespace(
            candle_id=i + 1,
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            ts_open=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=4 * i),
            open=Decimal(100),
            high=Decimal(102),
            low=Decimal(99),
            close=Decimal(101),
            volume=Decimal("0.1"),
            source="local-test",
        )
        for i in range(count)
    ]
    repo = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(return_value=None),
        list_candles=AsyncMock(return_value=rows),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    service = MarketDataBundleService(repo)
    service.market_service.sync_candles_from_provider = AsyncMock(return_value=rows)
    result = await service.get_bundle("btc-usdt-perp", "4h", 480, refresh=refresh)
    assert len(result["candles"]) == count
    assert result["coverage"]["requested_complete"] is False
    if refresh:
        service.market_service.sync_candles_from_provider.assert_awaited_once()
        repo.list_candles.assert_awaited_once()
    else:
        service.market_service.sync_candles_from_provider.assert_not_awaited()
        repo.list_candles.assert_awaited_once()
    assert result["cache_state"] == ("fresh" if count else "missing")
    assert result["warnings"]


@pytest.mark.parametrize("refresh", [False, True])
async def test_fresh_cache_does_not_swallow_explicit_refresh(refresh, monkeypatch):
    from app.services import market_data_bundle

    monkeypatch.setattr(market_data_bundle, "dataset_cache_status", lambda _: "fresh")
    # 缓存 payload 必须带 verified_max_ts 才算"含可核验窗口"，否则会被判失效
    # 并重算（2026-11-21）。这里用空 candles 表示"已核验但无数据"。
    cached = SimpleNamespace(
        payload_json={
            "candles": [],
            "cache_state": "fresh",
            "source_max_ts": None,
            "verified_max_ts": None,
        }
    )
    repo = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(return_value=cached),
        list_candles=AsyncMock(return_value=[]),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    service = MarketDataBundleService(repo)
    service.market_service.sync_candles_from_provider = AsyncMock(return_value=[])
    await service.get_bundle("btc-usdt-perp", "4h", 480, refresh=refresh)
    if refresh:
        service.market_service.sync_candles_from_provider.assert_awaited_once()
        repo.upsert_computed_dataset_cache.assert_awaited_once()
    else:
        service.market_service.sync_candles_from_provider.assert_not_awaited()
        repo.upsert_computed_dataset_cache.assert_not_awaited()


@pytest.mark.parametrize("problem", ["exception", "empty"])
@pytest.mark.parametrize("has_cache", [False, True])
async def test_refresh_failure_preserves_nonempty_lkg_or_local_facts(
    problem, has_cache, monkeypatch
):
    from copy import deepcopy

    from app.services import market_data_bundle

    monkeypatch.setattr(market_data_bundle, "dataset_cache_status", lambda _: "fresh")
    row = SimpleNamespace(
        candle_id=1,
        instrument_id="btc-usdt-perp",
        timeframe="4h",
        ts_open=datetime(2026, 1, 1, tzinfo=UTC),
        open=Decimal(100),
        high=Decimal(102),
        low=Decimal(99),
        close=Decimal(101),
        volume=Decimal("0.1"),
        source="local-test",
    )
    wire = {key: getattr(row, key) for key in ("open", "high", "low", "close", "volume")}
    # 缓存 payload 现在记录"最后一根已核验收盘时刻"（2026-11-21）；
    # 夹具必须与产出一致，否则会被判成不含可核验窗口而重算。
    original = {
        "candles": [wire],
        "warnings": [],
        "source_max_ts": row.ts_open,
        "verified_max_ts": row.ts_open,
    }
    cached = SimpleNamespace(payload_json=deepcopy(original)) if has_cache else None
    repo = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(return_value=cached),
        list_candles=AsyncMock(return_value=[row]),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    service = MarketDataBundleService(repo)
    service.market_service.sync_candles_from_provider = AsyncMock(
        side_effect=RuntimeError("controlled provider failure") if problem == "exception" else None,
        return_value=[],
    )
    result = await service.get_bundle("btc-usdt-perp", "4h", 480, refresh=True)
    assert len(result["candles"]) == 1 and Decimal(result["candles"][0]["close"]) == 101
    assert result["cache_state"] == "stale" and result["refresh_error"]
    assert result["warnings"]
    if has_cache:
        assert cached.payload_json == original
        repo.upsert_computed_dataset_cache.assert_not_awaited()


async def test_short_successful_provider_response_keeps_the_full_persisted_window():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    rows = [
        SimpleNamespace(
            candle_id=i + 1,
            instrument_id="btc-usdt-perp",
            timeframe="4h",
            ts_open=start + timedelta(hours=4 * i),
            open=Decimal(100),
            high=Decimal(102),
            low=Decimal(99),
            close=Decimal(101),
            volume=Decimal("0.1"),
            source="local-test",
        )
        for i in range(12)
    ]
    repo = SimpleNamespace(
        get_computed_dataset_cache=AsyncMock(return_value=None),
        list_candles=AsyncMock(return_value=rows),
        upsert_computed_dataset_cache=AsyncMock(),
    )
    service = MarketDataBundleService(repo)
    service.market_service.sync_candles_from_provider = AsyncMock(return_value=rows[-2:])
    result = await service.get_bundle("btc-usdt-perp", "4h", 480, refresh=True)
    assert len(result["candles"]) == 12
    assert datetime.fromisoformat(result["candles"][-1]["ts_open"]) == rows[-1].ts_open
