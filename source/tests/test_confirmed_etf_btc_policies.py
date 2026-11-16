"""User-confirmed ETF funding and BTC protection-cost rules."""

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.main import create_app
from app.schemas.etf_simulation import EtfSimulationParams
from app.services.ashare_etf_costs import estimate_order
from app.services.ashare_etf_rebalance import HALO_ROTATION_UNIVERSE
from app.services.ashare_etf_simulation import (
    ALL_HALO_CODES,
    CASHFLOW_CODE,
    NavSeries,
    _buy_underallocated,
    _SimState,
    run_simulation,
)
from app.services.btc_derivatives.cached_cost_state import project_cached_cost_state
from app.services.btc_derivatives.market_state_engine import (
    build_market_state,
    withdraw_protection_evidence,
)
from app.services.btc_derivatives.protection_state import cost_state


def basket(start=date(2025, 2, 20), end=date(2025, 3, 7)):
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    days = [day for day in days if day.weekday() < 5]
    return {
        code: NavSeries(code, "SZ", [(day, 1.0) for day in days])
        for code in (*ALL_HALO_CODES, CASHFLOW_CODE)
    }


def test_seven_etf_start_and_same_initial_orders_even_if_prelisting_prices_exist():
    result = run_simulation(
        nav_by_code=basket(),
        from_month=date(2025, 2, 1),
        to_date=date(2025, 3, 7),
        now=datetime(2025, 3, 10, tzinfo=UTC),
        params=EtfSimulationParams(initial_capital=Decimal("1400"), period_amount=Decimal("0")),
    )
    assert result["meta"]["replay_start"] == "2025-02-27"
    assert all(point["date"] >= "2025-02-27" for point in result["series"])
    anchor = result["series"][0]
    assert anchor["cashflow_shares"] == 100
    assert Decimal(anchor["cashflow_cash_value"]) == Decimal("94.90")
    assert Decimal(anchor["total_value"]) == Decimal(anchor["lump_sum_value"])
    assert Decimal(anchor["return_pct"]) == Decimal(anchor["lump_sum_return_pct"]) < 0
    assert all(p["total_value"] == p["lump_sum_value"] for p in result["series"])


def test_missing_seventh_etf_prevents_a_partial_six_etf_replay():
    nav = basket()
    nav[CASHFLOW_CODE].points = []
    result = run_simulation(
        nav_by_code=nav,
        from_month=date(2025, 2, 1),
        to_date=date(2025, 3, 7),
        now=datetime(2025, 3, 10, tzinfo=UTC),
        params=EtfSimulationParams(),
    )
    assert result["series"] == [] and result["events"] == []
    assert result["meta"]["replay_start"] is None
    assert result["meta"]["source_status"] == "partial"


def test_lump_sum_uses_final_capital_and_whole_lots_with_reproducible_costs():
    result = run_simulation(
        nav_by_code=basket(),
        from_month=date(2025, 2, 1),
        to_date=date(2025, 3, 7),
        now=datetime(2025, 3, 10, tzinfo=UTC),
        params=EtfSimulationParams(
            initial_capital=Decimal("1400"), period_amount=Decimal("700"), frequency="week"
        ),
    )
    meta, anchor = result["meta"], result["series"][0]
    shares = meta["lump_sum_initial_shares"]
    assert set(shares) == set(ALL_HALO_CODES) | {CASHFLOW_CODE}
    assert all(value % 100 == 0 for value in shares.values())
    opening_assets = sum(Decimal(value) for value in shares.values())  # synthetic price is 1
    opening_cash = Decimal(meta["lump_sum_initial_cash"])
    friction = Decimal(meta["lump_sum_initial_friction"])
    assert opening_assets + opening_cash == Decimal(anchor["lump_sum_value"])
    assert opening_assets + opening_cash + friction == Decimal(
        result["summary"]["final_cost_value"]
    )


def test_cashflow_holdings_do_not_change_halo_weights_or_buy_decisions():
    nav = basket()
    day = date(2025, 2, 27)
    params = EtfSimulationParams()
    states = [
        _SimState(
            shares=dict.fromkeys(ALL_HALO_CODES, 0), cash=Decimal("1200"), invested=Decimal("1200")
        ),
        _SimState(
            shares=dict.fromkeys(ALL_HALO_CODES, 0),
            cash=Decimal("1200"),
            invested=Decimal("1200"),
            cashflow_shares=100000,
            cashflow_cash=Decimal("5000"),
        ),
    ]
    outcomes = [_buy_underallocated(state, nav, day, params) for state in states]
    assert outcomes[0] == outcomes[1]
    assert states[0].shares == states[1].shares and states[0].cash == states[1].cash


def test_buy_and_sell_costs_are_symmetric_and_rounded_before_cash_settlement():
    args = (100, Decimal("1.000"), Decimal("0.00025"), Decimal("5"), Decimal("0.001"))
    assert estimate_order(*args, side="BUY") == tuple(
        map(Decimal, ("100.00", "5.00", "0.10", "105.10"))
    )
    assert estimate_order(*args, side="SELL") == tuple(
        map(Decimal, ("100.00", "5.00", "0.10", "94.90"))
    )


def test_execution_api_applies_assumptions_to_both_sleeves_and_conserves_cash():
    async def no_database():
        yield None

    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = no_database
    request = {
        "mode": "monthly_dca",
        "period_cash_to_invest": "1407.00",
        "cashflow_price": "1.000",
        "halo_positions": [
            {"symbol": item.symbol, "shares": 0, "cost_price": "0", "current_price": "1.000"}
            for item in HALO_ROTATION_UNIVERSE
        ],
    }
    with TestClient(app) as client:
        response = client.post("/api/v1/etf/rebalance/plan", json=request)
    assert response.status_code == 200
    plan = response.json()
    assert plan["calculation_version"] == "etf-execution-decimal-cent-v2"
    rules = plan["execution_constraints"]
    assert (rules["fee_rate"], rules["min_fee"], rules["slippage_rate"]) == (
        "0.00025",
        "5",
        "0.001",
    )
    cashflow = plan["contribution"]
    assert cashflow["cashflow_shares"] == 100
    assert Decimal(cashflow["cashflow_estimated_total"]) == Decimal("105.10")
    assert Decimal(cashflow["cashflow_cash_left"]) == Decimal("95.90")
    cash = Decimal(plan["cash"]["initial_cash_to_invest"])
    for order in plan["orders"]:
        gross = Decimal(order["price"]) * order["shares"]
        friction = Decimal(order["fee_estimate"]) + Decimal(order["slippage_estimate"])
        amount = Decimal(order["estimated_amount"])
        assert amount == (gross + friction if order["side"] == "BUY" else gross - friction)
        cash += amount if order["side"] == "SELL" else -amount
    assert cash == Decimal(plan["cash"]["cash_left"]) >= 0


@pytest.mark.parametrize("value", [0, 0.01, 0.02, 0.05])
def test_btc_cost_is_observed_without_unverified_cheap_or_expensive_rating(value):
    reading = {"protection_cost_regime": {"state": "expensive", "current_put_cost_pct": value}}
    assert cost_state(reading) == "unrated"


def test_legacy_cost_rating_is_withdrawn_without_mutating_history_or_quarantine():
    analysis = build_market_state(
        price_oi_state="flat",
        funding_state="neutral",
        iv_state="iv_neutral",
        skew_state="skew_neutral",
        wall_movement={},
        max_pain_movement="data_insufficient",
        data_quality_status="live",
        hedge_cost_state="cheap",
    )
    analysis["protection_cost_regime"] = {
        "state": "cheap",
        "label": "保护成本偏低",
        "current_put_cost_pct": 0.012,
    }
    analysis["evidence_groups"]["hedge_cost"].update(
        cost_state="cheap", conclusion="保护成本偏低", signals=["cheap"]
    )
    original = {
        "joint_analysis": analysis,
        "options": {
            "metrics": {"protection_cost_regime": dict(analysis["protection_cost_regime"])}
        },
        "snapshot_state": "live",
    }
    frozen = deepcopy(original)
    view, changed = project_cached_cost_state(original)
    assert changed and original == frozen
    regime = view["options"]["metrics"]["protection_cost_regime"]
    assert regime["state"] == "unrated" and regime["current_put_cost_pct"] == 0.012
    assert "偏低" not in regime["label"]
    assert project_cached_cost_state(view) == (view, False)
    assert cost_state(withdraw_protection_evidence(analysis)) == "data_insufficient"
