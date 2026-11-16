"""The ETF plan must use the same targets and only sell on a verified review."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.api.v1.endpoints import ashare_etf
from app.main import create_app
from app.schemas.etf_simulation import DEFAULT_TARGET_WEIGHTS
from app.services.ashare_etf_rebalance import HALO_ROTATION_UNIVERSE, HALO_TARGET_WEIGHTS_DEFAULT
from app.services.cn_etf_calendar import quarterly_review_status


def _client():
    app = create_app(enable_lifespan=False)

    async def dummy():
        yield None

    app.dependency_overrides[get_db_session] = dummy
    return TestClient(app)


def _payload():
    return {
        "mode": "quarterly_rebalance",
        "period_cash_to_invest": "714.00",
        "cashflow_price": "1.010",
        "min_fee": 1,
        "fee_rate": 0,
        "slippage_rate": 0,
        "positions": [
            {
                "symbol": item.symbol,
                "shares": 10000 if item.code == "512400" else 100,
                "cost_price": "0.5",
                "current_price": "1.0",
            }
            for item in HALO_ROTATION_UNIVERSE
        ],
    }


@pytest.mark.parametrize(
    ("day", "offset", "expected"),
    [
        ("2026-09-29T05:00:00+00:00", 0, "outside_review"),
        ("2026-09-30T05:00:00+00:00", 0, "review"),
        ("2026-10-01T05:00:00+00:00", 1, "outside_review"),
        ("2026-10-08T05:00:00+00:00", 1, "review"),
        ("2026-10-09T05:00:00+00:00", 2, "review"),
        ("2026-12-31T05:00:00+00:00", 1, "calendar_unavailable"),
        ("2027-01-04T05:00:00+00:00", 0, "calendar_unavailable"),
    ],
)
def test_review_dates_use_verified_exchange_calendar(day, offset, expected):
    assert quarterly_review_status(datetime.fromisoformat(day), offset) == expected


def test_review_uses_china_date_and_requires_aware_time():
    assert quarterly_review_status(datetime(2026, 9, 29, 16, tzinfo=timezone.utc), 0) == "review"
    with pytest.raises(ValueError, match="timezone-aware"):
        quarterly_review_status(datetime(2026, 9, 30), 0)


def test_execution_targets_are_simulation_targets():
    # Execution weights are the simulation's canonical Decimal weights —
    # the two features share one HALO-internal target map, no float copy.
    assert HALO_TARGET_WEIGHTS_DEFAULT == {
        item.symbol: DEFAULT_TARGET_WEIGHTS[item.code] for item in HALO_ROTATION_UNIVERSE
    }


@pytest.mark.parametrize("status", ["outside_review", "calendar_unavailable"])
def test_api_blocks_sells_and_splits_period_cash(monkeypatch, status):
    monkeypatch.setattr(ashare_etf, "quarterly_review_status", lambda *_: status)
    with _client() as client:
        response = client.post("/api/v1/ashare-etf/rebalance/plan", json=_payload())
    assert response.status_code == 200
    data = response.json()
    assert data["mode"] == "monthly_dca"
    assert data["review_status"] == status
    assert all(order["side"] == "BUY" for order in data["orders"])
    assert Decimal(data["contribution"]["halo_cash"]) == Decimal("612.00")
    assert Decimal(data["contribution"]["cashflow_cash"]) == Decimal("102.00")
    assert data["contribution"]["cashflow_shares"] == 100
    assert Decimal(data["contribution"]["cashflow_estimated_total"]) == Decimal("102.00")
    assert Decimal(data["contribution"]["cashflow_cash_left"]) == Decimal("0")
    # Response target_weights stay dimensionless display floats (rounded to
    # 6 dp); the Decimal map is their canonical source.
    assert data["target_weights"] == {
        symbol: round(float(weight), 6) for symbol, weight in HALO_TARGET_WEIGHTS_DEFAULT.items()
    }


def test_api_review_can_sell_but_missing_cashflow_price_cannot_buy(monkeypatch):
    monkeypatch.setattr(ashare_etf, "quarterly_review_status", lambda *_: "review")
    payload = _payload()
    payload.pop("cashflow_price")
    with _client() as client:
        response = client.post("/api/v1/ashare-etf/rebalance/plan", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["review_status"] == "review"
    assert any(order["side"] == "SELL" for order in data["orders"])
    assert data["contribution"]["cashflow_shares"] == 0
    assert Decimal(data["contribution"]["cashflow_cash_left"]) == Decimal("102.00")
