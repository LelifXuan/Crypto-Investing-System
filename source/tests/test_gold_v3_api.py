"""Tests for gold V3 API endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.main import create_app


async def _dummy_db_session():
    yield None


def _client() -> TestClient:
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    return TestClient(app)


def test_gold_v3_allocation_refuses_to_return_a_fixed_example() -> None:
    with _client() as client:
        resp = client.get("/api/v1/gold/v3/allocation")
        operation = client.get("/openapi.json").json()["paths"]["/api/v1/gold/v3/allocation"]["get"]
    assert resp.status_code == 409
    assert "固定示例" in resp.json()["detail"]
    assert operation["deprecated"] is True
    assert "409" in operation["responses"]
    assert "200" not in operation["responses"]


def test_gold_derivatives_endpoint() -> None:
    """GET /gold/derivatives should return OI/funding/COT snapshot."""
    with _client() as client:
        resp = client.get("/api/v1/gold/derivatives")
    assert resp.status_code == 200
    data = resp.json()
    assert "oi_change_4w" in data
    assert "funding_rate" in data
    assert "cot_net_spec_percentile" in data
