"""Missing divergence inputs remain availability, including old cached summaries."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from test_writer_api_boundary import owned_api as owned_api

from app.repositories.market_repository import MarketRepository
from app.services.alerts_bundle import AlertsBundleService
from app.services.cache_registry import alerts_bundle_cache_key
from app.services.terminal_summary_engine import _decision_describe_divergence, _decision_matrix_row


@pytest.mark.asyncio
async def test_empty_candle_endpoint_reports_unknown_instead_of_neutral(owned_api, monkeypatch):
    _, app = owned_api
    monkeypatch.setattr(
        "app.services.indicator_matrix.IndicatorMatrixService.get_matrix",
        AsyncMock(return_value={}),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/alerts/divergence?instrument_id=btc-usdt-perp&timeframe=1h"
        )
        schema = (await client.get("/openapi.json")).json()
    assert response.status_code == 200, response.text
    overall = response.json()["overall"]
    assert overall["tone"] == "unavailable"
    assert overall["availability_reason"] == "insufficient_data"
    assert overall["score"] is overall["confidence"] is None
    assert "无法评估" in overall["message"]
    score_schema = schema["components"]["schemas"]["DivergenceOverallRead"]["properties"]["score"]
    assert {item.get("type") for item in score_schema["anyOf"]} == {"number", "null"}


@pytest.mark.asyncio
async def test_old_missing_summary_is_projected_without_rewriting_the_cache(owned_api):
    manager, _ = owned_api
    now = datetime.now(UTC)
    payload = {
        "divergence_summary": {
            "instrument_id": "btc-usdt-perp",
            "timeframe": "1h",
            "generated_at": now.isoformat(),
            "overall": {
                "tone": "neutral",
                "title": "",
                "score": 0.0,
                "confidence": 0.0,
                "leaders": [],
                "message": "insufficient_data",
            },
            "signals": [],
            "filters": [],
        },
        "technical_risk": {"divergence": {"status": "none", "direction": "neutral", "score": 0}},
        "final_decision": {},
        "alert_events": [],
    }
    original = deepcopy(payload)
    key = alerts_bundle_cache_key("btc-usdt-perp", "1h")
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="alerts",
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            payload_json=payload,
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            data_ts=now,
            source_updated_at=now,
            expires_at=now + timedelta(hours=1),
        )
    async with manager.session() as session:
        repository = MarketRepository(session)
        bundle = await AlertsBundleService(repository).get_bundle(
            "btc-usdt-perp", "1h", allow_refresh=False
        )
        view = bundle.model_dump(mode="json")
        assert view["divergence_summary"]["overall"]["tone"] == "unavailable"
        assert view["divergence_summary"]["overall"]["score"] is None
        risk = view["technical_risk"]["divergence"]
        assert risk["status"] == "unavailable" and risk["direction"] is None
        row = _decision_matrix_row(
            {
                "key": "divergence_summary",
                "label": "背离风险",
                "source": "divergence_summary",
                "weight": 0.12,
            },
            base_summary={},
            strategy_decision={},
            chip={},
            divergence=risk,
            timeframe_snapshots={},
        )
        assert row["direction"] == "missing" and row["evidence_strength"] == 0
        assert _decision_describe_divergence(risk) == "背离数据不足，暂无法评估。"
        assert (await repository.get_page_snapshot_cache(key)).payload_json == original
