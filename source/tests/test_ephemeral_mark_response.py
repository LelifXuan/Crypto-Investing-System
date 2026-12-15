"""Unpersisted live quotes must satisfy the existing HTTP response contract."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import market_prices
from app.db.models.market import MarkPrice
from app.schemas.market import MarkPriceRead


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    async def get_instrument(self, instrument_id):
        return None

    monkeypatch.setattr(market_prices.MarketRepository, "get_instrument", get_instrument)


@pytest.mark.parametrize("stored_id", [None, 37])
def test_read_only_live_mark_serializes_without_changing_quote(monkeypatch, stored_id):
    quote = MarkPrice(
        mark_id=stored_id,
        instrument_id="btc-usdt-perp",
        mark_price=Decimal("62401.125"),
        source="fixture:quote",
        ts_event=datetime(2026, 8, 31, tzinfo=timezone.utc),
    )
    lkg_calls: list[str] = []
    refresh_calls: list[dict] = []

    async def lkg_mark(self, instrument_id):  # noqa: ANN001
        lkg_calls.append(instrument_id)
        return quote

    def schedule_refresh(instrument_id, *, persist_live):  # noqa: ANN001
        refresh_calls.append({"instrument_id": instrument_id, "persist_live": persist_live})

    # 解耦批 3（2026-10-11）：prefer_live 读路径改为零外呼的 get_lkg_mark；
    # 报价过期（fixture 时间戳远早于 15s 阈值）时端点必须安排去重后台刷新，
    # 且绝不退回请求路径内的同步外呼。
    monkeypatch.setattr(market_prices.MarketService, "get_lkg_mark", lkg_mark)
    monkeypatch.setattr(market_prices, "_schedule_live_mark_refresh", schedule_refresh)
    app = FastAPI()

    @app.get("/quote", response_model=MarkPriceRead | None)
    async def endpoint():
        return await market_prices.get_latest_mark(
            instrument_id="btc-usdt-perp",
            prefer_live=True,
            persist_live=False,
            session=None,
            _=None,
        )

    with TestClient(app) as client:
        response = client.get("/quote")
    assert response.status_code == 200
    data = response.json()
    assert data["mark_id"] == (stored_id if stored_id is not None else 0)
    assert Decimal(data["mark_price"]) == Decimal("62401.125")
    assert data["source"] == "fixture:quote"
    assert lkg_calls == ["btc-usdt-perp"]
    assert refresh_calls == [{"instrument_id": "btc-usdt-perp", "persist_live": False}]


def test_fresh_lkg_mark_does_not_schedule_background_refresh(monkeypatch):
    """快照新鲜（≤15s）时端点直接返回，不安排后台刷新（避免无谓外呼）。"""
    quote = MarkPrice(
        mark_id=0,
        instrument_id="btc-usdt-perp",
        mark_price=Decimal("62401.125"),
        source="fixture:quote",
        ts_event=datetime.now(timezone.utc),
    )
    refresh_calls: list[dict] = []

    async def lkg_mark(self, instrument_id):  # noqa: ANN001
        return quote

    def schedule_refresh(instrument_id, *, persist_live):  # noqa: ANN001
        refresh_calls.append({"instrument_id": instrument_id, "persist_live": persist_live})

    monkeypatch.setattr(market_prices.MarketService, "get_lkg_mark", lkg_mark)
    monkeypatch.setattr(market_prices, "_schedule_live_mark_refresh", schedule_refresh)
    app = FastAPI()

    @app.get("/quote", response_model=MarkPriceRead | None)
    async def endpoint():
        return await market_prices.get_latest_mark(
            instrument_id="btc-usdt-perp",
            prefer_live=True,
            persist_live=True,
            session=None,
            _=None,
        )

    with TestClient(app) as client:
        response = client.get("/quote")
    assert response.status_code == 200
    assert refresh_calls == []
