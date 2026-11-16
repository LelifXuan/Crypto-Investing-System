"""Long gold chart history must remain bounded, attributable and decision-neutral."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_gold_policy_write import gold_client as _gold_client

from app.api.v1.endpoints import gold

gold_client = _gold_client


def _candles(count):
    start = datetime(2022, 1, 1, tzinfo=UTC)
    return [
        SimpleNamespace(
            ts_open=start + timedelta(days=index),
            open=Decimal("2000") + Decimal(index) / 100,
            high=Decimal("2002") + Decimal(index) / 100,
            low=Decimal("1998") + Decimal(index) / 100,
            close=Decimal("2000") + Decimal(index) / 100,
            volume=Decimal("42"),
            source="synthetic:gold",
        )
        for index in range(count)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("count, expected_count", [(900, 900), (1400, 1233)])
async def test_long_history_reaches_charts_without_changing_decision_window(
    gold_client, monkeypatch, count, expected_count
):
    candles = _candles(count)

    async def list_candles(_repository, _instrument, _timeframe, limit=200):
        return candles[-limit:]

    monkeypatch.setattr(gold, "_macro_payload", AsyncMock(return_value={}))
    monkeypatch.setattr(gold.MarketRepository, "list_candles", list_candles)
    response = gold_client.get("/api/v1/gold/workbench")
    assert response.status_code == 200
    payload = response.json()
    token = payload["chart_series_or_chart_token"]
    assert token["count"] == expected_count
    assert token["decision_window_count"] == 220
    assert token["display_window_count"] == 220
    assert token["history_interrupted"] is False
    chart = gold_client.get(token["path"]).json()
    assert len(chart["candles"]) == expected_count
    assert chart["candles"][0]["source"] == "synthetic:gold"

    expected_market, expected_tech = gold._build_xaut_market_view(candles[-220:])
    # ma50/sma200/price 是 Decimal 合同值（app/core/float_caliber.py），JSON 边界
    # 输出十进制字符串；比较前转 float 保持 pytest.approx 容差语义。
    assert float(payload["technical_summary"]["ma50"]) == pytest.approx(
        float(expected_market["sma_50"])
    )
    assert payload["technical_summary"]["rsi14"] == pytest.approx(expected_tech["rsi_14"])
    assert payload["technical_summary"]["ema20_distance"] == pytest.approx(
        expected_tech["ema20_distance"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "problem", ["source", "gap", "duplicate", "invalid", "latest_duplicate", "latest_invalid"]
)
async def test_chart_history_stops_at_a_source_or_daily_gap(gold_client, monkeypatch, problem):
    candles = _candles(900)
    if problem == "source":
        candles[350].source = "other-source"
    elif problem == "gap":
        candles[350].ts_open -= timedelta(days=1)
    elif problem == "duplicate":
        candles[350].ts_open = candles[351].ts_open
    elif problem == "invalid":
        candles[350].close = Decimal("0")
    elif problem == "latest_duplicate":
        candles[-2].ts_open = candles[-1].ts_open
    else:
        candles[-1].close = Decimal("0")

    async def list_candles(_repository, _instrument, _timeframe, limit=200):
        return candles[-limit:]

    monkeypatch.setattr(gold, "_macro_payload", AsyncMock(return_value={}))
    monkeypatch.setattr(gold.MarketRepository, "list_candles", list_candles)
    response = gold_client.get("/api/v1/gold/workbench")
    assert response.status_code == 200
    payload = response.json()
    token = payload["chart_series_or_chart_token"]
    expected_count = 0 if problem in {"latest_duplicate", "latest_invalid"} else 549
    assert token["count"] == expected_count
    assert token["history_interrupted"] is True
    chart = gold_client.get(token["path"]).json()
    if expected_count:
        assert chart["candles"][0]["ts_open"] == candles[351].ts_open.isoformat()
    else:
        assert chart["candles"] == []
        assert payload["technical_summary"]["price"] is None
