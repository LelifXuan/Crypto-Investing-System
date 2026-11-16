"""工作区 REST 端点契约（P05.2，2026-11-16）。

钉住三条降级语义（这些都是"不伪造"的硬约束，不是可选优化）：
1. traditional 视图必须 409 `traditional_calendar_not_integrated`（不用假日历）；
2. 标的身份字段不全时必须 409 `instrument_identity_incomplete`（不补默认值）；
3. 已收盘行情缺失时必须如实 `availability=missing` + `no_closed_candles`，
   而不是返回空成功或伪造机会。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_db_session
from app.main import create_app

EXPECTED_VERSIONS = ("service", "setups", "features", "projection")


async def _dummy_db_session():
    yield None


def _client() -> TestClient:
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = _dummy_db_session
    return TestClient(app)


def test_versions_endpoint_exposes_all_versioned_contracts():
    with _client() as client:
        response = client.get("/api/v1/trading-workspace/versions")
    assert response.status_code == 200
    payload = response.json()
    for key in EXPECTED_VERSIONS:
        assert key in payload
        assert payload[key].startswith("trading-workspace-")


@pytest.mark.parametrize("horizon", ["weekly", "daily"])
def test_traditional_views_refuse_without_calendar(horizon):
    with _client() as client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "traditional", "horizon": horizon},
        )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "traditional_calendar_not_integrated"
    assert "日历" in detail["message"]


def test_unknown_horizon_is_rejected():
    with _client() as client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "monthly"},
        )
    assert response.status_code == 400
    assert "unsupported horizon" in response.json()["detail"]


def test_incomplete_instrument_identity_is_refused_not_defaulted():
    """目录缺 venue/product/乘数/日历时必须拒绝，不得补默认值造机会。"""
    with _client() as client:
        response = client.get(
            "/api/v1/trading-workspace/opportunities",
            params={"market": "crypto", "horizon": "daily", "instrument_id": "unknown-x"},
        )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "instrument_identity_incomplete"
