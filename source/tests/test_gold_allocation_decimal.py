"""Legacy allocation previews must not round amounts through binary float."""

from decimal import Decimal

from test_gold_allocation_api import _client, _payload

from app.services.gold_allocation_engine import PortfolioInput, _portfolio_gaps


def test_allocation_uses_exact_decimal_for_cash_cap_and_output():
    payload = _payload()
    payload["portfolio"].update(
        total_portfolio_value="999999999999999999.99",
        current_gold_value="0",
        monthly_new_cash="9007199254740993.12",
    )
    with _client() as client:
        response = client.post("/api/v1/gold/allocation/plan", json=payload)
    assert response.status_code == 200
    result = response.json()
    assert isinstance(result["suggested_this_month"], str)
    assert Decimal(result["suggested_this_month"]) == Decimal("2702159776422297.93")
    assert result["data_quality"]["monetary_formula_version"] == "gold-allocation-decimal-v2"


def test_allocation_does_not_recommend_more_than_available_to_the_cent():
    payload = _payload()
    payload["portfolio"].update(current_gold_value="0", monthly_new_cash="0.006")
    payload["options"].update(max_monthly_gold_cash_fraction=1, prefer_staged_execution=False)
    with _client() as client:
        response = client.post("/api/v1/gold/allocation/plan", json=payload)
    assert response.status_code == 200
    assert Decimal(response.json()["suggested_this_month"]) <= Decimal("0.006")


def test_zero_monthly_cash_fraction_is_not_replaced_by_the_default():
    payload = _payload()
    payload["portfolio"].update(current_gold_value="0", monthly_new_cash="10000")
    payload["options"]["max_monthly_gold_cash_fraction"] = 0
    with _client() as client:
        response = client.post("/api/v1/gold/allocation/plan", json=payload)
    assert response.status_code == 200
    assert Decimal(response.json()["suggested_this_month"]) == 0


def test_allocation_threshold_keeps_a_cent_at_large_portfolio_sizes():
    portfolio = PortfolioInput(
        total_portfolio_value=Decimal("100000000000000000.00"),
        current_gold_value=Decimal("4999999999999999.99"),
    )
    lower_gap, upper_gap, state = _portfolio_gaps(portfolio, {"min": 0.05, "max": 0.08})
    assert lower_gap == Decimal("0.01")
    assert upper_gap == 0
    assert state == "underweight"


def test_legacy_get_is_marked_deprecated_in_openapi():
    with _client() as client:
        operation = client.get("/openapi.json").json()["paths"]["/api/v1/gold/allocation"]["get"]
    assert operation["deprecated"] is True
    assert "409" in operation["responses"]
    assert "200" not in operation["responses"]
