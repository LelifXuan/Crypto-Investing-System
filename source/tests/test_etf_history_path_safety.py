"""User-controlled ETF codes may never escape or misidentify cache files."""

import json
from datetime import date

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.ashare_etf import _equity_curve
from app.main import create_app
from app.schemas.etf_equity_curve import EtfEquityCurvePosition, EtfEquityCurveRequest
from app.services import ashare_etf_history as history


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code", ["../sentinel", "..\\sentinel", "561560/../1", "１２３４５６", "C:/a"]
)
async def test_history_code_cannot_read_outside_cache(tmp_path, monkeypatch, code):
    cache = tmp_path / "fund_history"
    cache.mkdir()
    sentinel = tmp_path / "sentinel.json"
    original = json.dumps(
        {
            "code": "sentinel",
            "market": "SH",
            "secid": "1",
            "source": "unknown",
            "coverage_start": "2026-01-01",
            "coverage_end": "2026-01-01",
            "last_updated": "2026-01-01T00:00:00+00:00",
            "points": [{"date": "2026-01-01", "close": "123.45"}],
        }
    ).encode()
    sentinel.write_bytes(original)
    monkeypatch.setattr(history, "cache_dir", lambda: cache)
    with pytest.raises(ValueError, match="invalid_etf_code"):
        await history.EtfHistoryService().get_snapshot(
            code, from_date=date(2026, 1, 1), to_date=date(2026, 1, 1), fetch=False
        )
    assert sentinel.read_bytes() == original


@pytest.mark.asyncio
async def test_cache_identity_must_match_requested_instrument(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "cache_dir", lambda: tmp_path)
    (tmp_path / "561560.json").write_text(
        json.dumps(
            {
                "code": "512660",
                "market": "SH",
                "secid": "1.512660",
                "source": "unknown",
                "coverage_start": "2026-01-01",
                "coverage_end": "2026-01-01",
                "last_updated": "2026-01-01T00:00:00+00:00",
                "points": [{"date": "2026-01-01", "close": "1.0"}],
            }
        )
    )
    with pytest.raises(ValueError, match="etf_history_cache_identity_mismatch"):
        await history.EtfHistoryService().get_snapshot("561560", fetch=False)


def test_cache_symlink_cannot_point_outside_cache(tmp_path, monkeypatch):
    cache = tmp_path / "fund_history"
    cache.mkdir()
    sentinel = tmp_path / "sentinel.json"
    sentinel.write_text("unmodified")
    try:
        (cache / "561560.json").symlink_to(sentinel)
    except (OSError, NotImplementedError):
        pytest.skip("local OS does not permit unprivileged symlink creation")
    monkeypatch.setattr(history, "cache_dir", lambda: cache)
    with pytest.raises(ValueError, match="etf_history_path_outside_cache"):
        history.cache_path_for_code("561560")
    assert sentinel.read_text() == "unmodified"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "position, error",
    [
        ({"symbol": "561560.SH", "code": "../sentinel", "shares": 100}, "invalid_etf_code"),
        ({"symbol": "561560.SH", "code": "512660", "shares": 100}, "etf_position_code_mismatch"),
        ({"symbol": "561560.SZ", "code": "561560", "shares": 100}, "etf_position_market_mismatch"),
    ],
)
async def test_equity_endpoint_rejects_bad_or_mismatched_symbol(position, error):
    payload = EtfEquityCurveRequest(positions=[EtfEquityCurvePosition(**position)])
    with pytest.raises(HTTPException) as response:
        await _equity_curve(payload)
    assert response.value.status_code == 400 and response.value.detail == error


@pytest.mark.parametrize("path", ["/api/v1/ashare-etf/equity-curve", "/api/v1/etf/equity-curve"])
def test_http_equity_contract_documents_and_rejects_invalid_codes(path):
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="test", tenant_id="test", username="test", roles=["viewer"], is_active=True
    )
    with TestClient(app) as client:
        response = client.post(
            path,
            json={"positions": [{"symbol": "561560.SH", "code": "../sentinel", "shares": 100}]},
        )
        assert response.status_code == 400 and response.json()["detail"] == "invalid_etf_code"
        assert "400" in client.get("/openapi.json").json()["paths"][path]["post"]["responses"]
