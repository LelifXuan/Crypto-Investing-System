"""A gold execution preview must preserve exact monetary input and output."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_gold_execution_api import _client, _payload

from app.api.v1.endpoints.gold import _execution_inputs
from app.schemas.gold_allocation import GoldExecutionPlanRequest


def test_exact_decimal_preview_and_output_version():
    amount = "9007199254740993.12345678"
    payload = _payload(
        daily_dca_amount=amount,
        dip_add_amount="0",
        available_cash=amount,
        quote={"price": "3", "updated_at": "2026-06-08T12:00:00+00:00"},
    )
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 200
    result = response.json()
    assert isinstance(result["execution"]["total_amount"], str)
    assert Decimal(result["execution"]["total_amount"]) == Decimal(amount)
    assert Decimal(result["execution"]["estimated_xaut_qty"]) == Decimal(
        "3002399751580331.04115226"
    )
    assert result["diagnostics"]["monetary_formula_version"] == "gold-execution-decimal-v2"


def test_amount_with_more_than_eight_decimal_places_is_rejected():
    payload = _payload(daily_dca_amount="0.000000006", available_cash="0.000000006")
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 422


@pytest.mark.parametrize("close", ["1e-320", "Infinity", "-1"])
def test_request_candle_price_must_fit_execution_price_contract(close):
    payload = _payload(
        quote=None,
        candles=[{"ts": "2026-06-08T12:00:00+00:00", "close": close}],
    )
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 422


def test_combined_amounts_use_decimal_precision_above_default_context():
    payload = _payload(
        daily_dca_amount="99999999999999999999999999999.11111111",
        dip_add_amount="0.88888889",
        available_cash="100000000000000000000000000000.00000000",
        quote={"price": "0.000000000000000001", "updated_at": "2026-06-08T12:00:00+00:00"},
    )
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 200
    result = response.json()
    assert result["dip_add"]["status"] == "triggered"
    assert Decimal(result["execution"]["total_amount"]) == Decimal("1e29")
    assert Decimal(result["execution"]["estimated_xaut_qty"]) == Decimal("1e47")


@pytest.mark.asyncio
async def test_database_quote_preserves_original_decimal_close():
    close = Decimal("9007199254740993.12345678")
    candle = SimpleNamespace(ts_open=datetime(2026, 6, 8, 12), close=close)
    repository = SimpleNamespace(list_candles=AsyncMock(return_value=[candle]))
    payload = GoldExecutionPlanRequest.model_validate(_payload(quote=None))
    quote, _, _ = await _execution_inputs(payload, repository)
    assert quote.price == close
    assert quote.updated_at == datetime(2026, 6, 8, 12, tzinfo=UTC)
