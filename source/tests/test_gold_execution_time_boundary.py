"""Gold execution previews must not treat future or ambiguous times as fresh."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import OperationalError
from test_gold_execution_api import _client, _payload

from app.api.v1.endpoints.gold import _aware, _execution_inputs
from app.schemas.gold_allocation import GoldExecutionPlanRequest


def test_database_naive_time_is_utc_and_offsets_are_normalized():
    assert _aware(datetime(2026, 6, 8, 12)) == datetime(2026, 6, 8, 12, tzinfo=UTC)
    value = datetime(2026, 6, 8, 20, tzinfo=timezone(timedelta(hours=8)))
    normalized = _aware(value)
    assert normalized == datetime(2026, 6, 8, 12, tzinfo=UTC)
    assert normalized.utcoffset() == timedelta(0)


@pytest.mark.parametrize("field", ["now", "quote", "candles"])
def test_user_supplied_execution_times_require_an_explicit_zone(field):
    payload = _payload()
    if field == "now":
        payload["now"] = "2026-06-08T12:05:00"
    elif field == "quote":
        payload["quote"]["updated_at"] = "2026-06-08T12:00:00"
    else:
        payload["candles"] = [{"ts": "2026-06-08T12:00:00", "close": 4400}]
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 422


def test_future_quote_never_produces_an_execution_plan():
    payload = _payload(quote={"price": 4400, "updated_at": "2026-06-08T12:06:00+00:00"})
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 200
    assert response.json()["execution"]["action"] == "manual_check"
    assert response.json()["quote"]["is_stale"] is True


def test_explicit_timezone_offsets_are_returned_as_utc():
    payload = _payload(
        quote={"price": 4400, "updated_at": "2026-06-08T20:00:00+08:00"},
        now="2026-06-08T20:05:00+08:00",
    )
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 200
    assert response.json()["as_of"] == "2026-06-08T12:05:00+00:00"
    assert response.json()["quote"]["updated_at"] == "2026-06-08T12:00:00+00:00"


@pytest.mark.parametrize("field", ["daily_dca_amount", "dip_add_amount", "available_cash", "quote"])
def test_nonfinite_execution_money_is_rejected(field):
    payload = _payload()
    if field == "quote":
        payload["quote"]["price"] = "Infinity"
    else:
        payload[field] = "Infinity"
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 422


@pytest.mark.parametrize(
    "cash, expected_total, expected_dip",
    [(400, 100, "insufficient_cash"), (600, 600, "triggered")],
)
def test_combined_gold_plan_cannot_exceed_available_cash(cash, expected_total, expected_dip):
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=_payload(available_cash=cash))
    assert response.status_code == 200
    result = response.json()
    assert Decimal(result["execution"]["total_amount"]) == Decimal(expected_total)
    assert result["dip_add"]["status"] == expected_dip


def test_exact_cash_boundary_is_not_rejected_by_binary_float_addition():
    payload = _payload(daily_dca_amount=0.1, dip_add_amount=0.2, available_cash=0.3)
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 200
    assert response.json()["dip_add"]["status"] == "triggered"
    assert Decimal(response.json()["execution"]["total_amount"]) == Decimal("0.3")


def test_dip_purchase_can_use_cash_when_base_purchase_was_already_recorded():
    payload = _payload(available_cash=500, executed_today=True)
    with _client() as client:
        response = client.post("/api/v1/gold/execution-plan", json=payload)
    assert response.status_code == 200
    assert response.json()["daily_dca"]["status"] == "already_executed"
    assert response.json()["dip_add"]["status"] == "triggered"
    assert Decimal(response.json()["execution"]["total_amount"]) == Decimal(500)


@pytest.mark.asyncio
async def test_database_failure_is_not_misreported_as_missing_quote():
    error = OperationalError("read", {}, RuntimeError("database locked"))
    repository = SimpleNamespace(list_candles=AsyncMock(side_effect=error))
    payload = GoldExecutionPlanRequest.model_validate(_payload(quote=None))
    with pytest.raises(OperationalError):
        await _execution_inputs(payload, repository)
