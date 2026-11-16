"""ETF execution estimates must reconcile with the actual displayed orders."""

import random
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.api.v1.endpoints import ashare_etf
from app.main import create_app
from app.services.ashare_etf_rebalance import (
    ETFPosition,
    PlanMode,
    RebalanceConfig,
    _candidate_buy_sizes,
    normalize_halo_target_weights,
    optimize_etf_rebalance,
)


def positions():
    return [
        ETFPosition("563010.SH", 1800, 2.124, 2.356),
        ETFPosition("512660.SH", 1400, 0.777, 1.646),
        ETFPosition("516950.SH", 1300, 0.932, 2.489),
        ETFPosition("512400.SH", 1100, 1.423, 1.55),
        ETFPosition("159930.SZ", 1200, 0.789, 1.9),
        ETFPosition("561560.SH", 600, 1.825, 2.326),
    ]


def test_order_cash_and_trade_count_match_the_aggregated_orders():
    initial_cash = 1900
    result = optimize_etf_rebalance(
        positions(),
        RebalanceConfig(mode=PlanMode.MONTHLY_DCA, cash_to_invest=initial_cash, min_fee=5),
    )
    net_cash = initial_cash + sum(
        order["estimated_amount"] if order["side"] == "SELL" else -order["estimated_amount"]
        for order in result["orders"]
    )
    assert result["cash"]["cash_left"] == pytest.approx(net_cash, abs=0.01)
    assert result["portfolio"]["trade_count"] == len(result["orders"])


def test_affordability_charges_minimum_fee_once_per_order():
    items = [ETFPosition(item.symbol, 0, 1, 1) for item in positions()]
    config = RebalanceConfig(mode=PlanMode.MONTHLY_DCA, cash_to_invest=1005, min_fee=5)
    sizes = _candidate_buy_sizes(
        items[0],
        {item.symbol: 0 for item in items},
        1005,
        items,
        config,
        normalize_halo_target_weights(None),
    )
    assert 1000 in sizes  # 10 lots × 100 yuan plus one 5-yuan fee = 1005.


def test_minimum_trade_amount_is_checked_for_the_whole_order():
    items = [ETFPosition(item.symbol, 0, 1, 1) for item in positions()]
    config = RebalanceConfig(mode=PlanMode.MONTHLY_DCA, cash_to_invest=2000, min_trade_amount=500)
    sizes = _candidate_buy_sizes(
        items[0],
        {item.symbol: 0 for item in items},
        2000,
        items,
        config,
        normalize_halo_target_weights(None),
    )
    assert any(size >= 500 for size in sizes)


def test_execution_api_preserves_price_precision_and_returns_money_as_decimal_text():
    async def no_database():
        yield None

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = no_database
    exact_price = "1.000000000000000001"
    payload = {
        "mode": "monthly_dca",
        "halo_cash_to_invest": "100.50",
        "min_fee": "0.50",
        "fee_rate": "0",
        "slippage_rate": "0",
        "halo_positions": [
            {
                "symbol": position.symbol,
                "shares": 100,
                "cost_price": "0.123456789012345678",
                "current_price": exact_price,
            }
            for position in positions()
        ],
    }
    with TestClient(app) as client:
        response = client.post("/api/v1/ashare-etf/rebalance/plan", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["calculation_version"] == "etf-execution-decimal-cent-v2"
    assert data["orders"]
    assert data["orders"][0]["price"] == exact_price
    assert data["rows"][0]["cost_price"] == "0.123456789012345678"
    assert all(isinstance(order["estimated_amount"], str) for order in data["orders"])
    assert Decimal(data["cash"]["cash_left"]) == Decimal("0.00")
    schemas = app.openapi()["components"]["schemas"]
    assert schemas["AShareEtfRebalanceOrder"]["properties"]["price"]["type"] == "string"
    assert (
        schemas["AShareEtfRebalancePlanResponse"]["properties"]["calculation_version"]["const"]
        == "etf-execution-decimal-cent-v2"
    )


@pytest.mark.parametrize("mode", [PlanMode.MONTHLY_DCA, PlanMode.QUARTERLY_REBALANCE])
def test_many_plans_conserve_cash_and_count_actual_orders(mode):
    rng = random.Random(20261104)
    for _ in range(30):
        items = [
            ETFPosition(
                item.symbol,
                rng.randrange(0, 21) * 100,
                Decimal(rng.randrange(700, 2501)) / 1000,
                Decimal(rng.randrange(700, 2501)) / 1000,
            )
            for item in positions()
        ]
        initial = Decimal(rng.randrange(5, 101) * 100)
        config = RebalanceConfig(
            mode=mode,
            cash_to_invest=initial,
            min_fee=Decimal("5"),
            fee_rate=Decimal("0.001"),
        )
        result = optimize_etf_rebalance(items, config)
        orders = result["orders"]
        net_cash = initial + sum(
            (
                order["estimated_amount"] if order["side"] == "SELL" else -order["estimated_amount"]
                for order in orders
            ),
            Decimal("0"),
        )
        assert result["cash"]["cash_left"] == net_cash >= 0
        assert result["portfolio"]["trade_count"] == len(orders) <= 6
        assert len({order["symbol"] for order in orders}) == len(orders)
        fees = sum((order["fee_estimate"] for order in orders), Decimal("0"))
        assert result["portfolio"]["after_total_value"] == (
            result["portfolio"]["before_total_value"] - fees
        )


def test_cashflow_uses_the_same_exact_lot_and_fee_rounding():
    async def no_database():
        yield None

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = no_database
    payload = {
        "mode": "monthly_dca",
        "period_cash_to_invest": "703.50",
        "cashflow_price": "1.000000000000000001",
        "min_fee": "0.50",
        "fee_rate": "0",
        "slippage_rate": "0",
        "halo_positions": [
            {
                "symbol": position.symbol,
                "shares": 100,
                "cost_price": "1.000",
                "current_price": "1.000",
            }
            for position in positions()
        ],
    }
    with TestClient(app) as client:
        response = client.post("/api/v1/ashare-etf/rebalance/plan", json=payload)
    assert response.status_code == 200
    contribution = response.json()["contribution"]
    assert contribution["cashflow_shares"] == 100
    assert Decimal(contribution["cashflow_estimated_total"]) == Decimal("100.50")
    assert Decimal(contribution["cashflow_cash_left"]) == Decimal("0.00")


def test_zero_net_sale_is_not_offered():
    result = optimize_etf_rebalance(
        positions(),
        RebalanceConfig(
            mode=PlanMode.QUARTERLY_REBALANCE,
            cash_to_invest=0,
            fee_rate=Decimal("1"),
        ),
    )
    assert not any(order["side"] == "SELL" for order in result["orders"])


def test_quote_fallback_rejects_nonfinite_price_and_preserves_decimal(monkeypatch):
    async def no_database():
        yield None

    exact_price = "1.234567890123456789"
    quote_items = [
        {
            "code": position.definition.code,
            "last_price": "NaN" if index == 0 else "1.0",
            "prev_close": exact_price if index == 0 else "1.0",
        }
        for index, position in enumerate(positions())
    ]
    monkeypatch.setattr(
        ashare_etf.quote_service,
        "get_quotes",
        AsyncMock(return_value={"groups": [{"items": quote_items}]}),
    )
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = no_database
    payload = {
        "mode": "monthly_dca",
        "halo_positions": [
            {"symbol": position.symbol, "shares": 100, "cost_price": "1"}
            for position in positions()
        ],
    }
    with TestClient(app) as client:
        response = client.post("/api/v1/ashare-etf/rebalance/plan", json=payload)
    assert response.status_code == 200
    rows = response.json()["rows"]
    assert next(row for row in rows if row["symbol"] == "563010.SH")["current_price"] == exact_price
