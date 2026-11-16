"""A failed divergence calculation cannot publish a fabricated safe snapshot."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
from test_writer_api_boundary import owned_api as owned_api

from app.core.config import settings
from app.db.models.instrument import Instrument
from app.integrations.gateio import GateIOPublicClient, GateMarketCandle
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.divergence import DivergenceService
from app.services.final_decision import FinalDecisionService
from app.services.indicator_matrix import IndicatorMatrixService
from app.services.market_data_bundle import MarketDataBundleService
from app.services.page_snapshot_cache import alerts_bundle_cache_key
from app.services.precompute import PrecomputeService
from app.workers import precompute_worker


@pytest.mark.asyncio
@pytest.mark.parametrize("had_previous", [False, True])
async def test_failed_divergence_marks_job_error_and_preserves_snapshot(
    owned_api, monkeypatch, caplog, had_previous
):
    manager, app = owned_api
    now = datetime.now(UTC)
    async with manager.writer_session() as session:
        session.add(
            Instrument(
                instrument_id="btc-usdt-perp",
                venue="GATEIO",
                symbol="BTC_USDT",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
            )
        )
    monkeypatch.setattr(
        GateIOPublicClient,
        "get_futures_candles",
        AsyncMock(
            return_value=[
                GateMarketCandle(
                    ts_open=now,
                    open=Decimal("100"),
                    high=Decimal("102"),
                    low=Decimal("99"),
                    close=Decimal("101"),
                    volume=Decimal("10"),
                    source="fixture:gate-candles",
                )
            ]
        ),
    )
    key = alerts_bundle_cache_key("btc-usdt-perp", "1h")
    previous = {
        "final_decision": {"marker": "previous-published-result"},
        "divergence_summary": {
            "instrument_id": "btc-usdt-perp",
            "timeframe": "1h",
            "overall": {
                "tone": "bearish",
                "title": "历史背离观察",
                "score": -0.6,
                "confidence": 0.6,
                "leaders": [],
                "message": "先前已发布",
            },
            "signals": [],
            "filters": [],
            "generated_at": now.isoformat(),
        },
    }
    if had_previous:
        async with manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key=key,
                page_type="alerts",
                instrument_id="btc-usdt-perp",
                timeframe="1h",
                payload_json=previous,
                status="ready",
                cache_state="fresh",
                snapshot_at=now,
                source_updated_at=now,
                expires_at=now + timedelta(hours=1),
            )
    monkeypatch.setattr(settings, "precompute_enabled", True)
    jobs = PrecomputeService()
    monkeypatch.setattr(jobs, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(precompute_worker, "db_manager", manager)
    monkeypatch.setattr(precompute_worker, "precompute_service", jobs)
    monkeypatch.setattr(
        MarketDataBundleService, "get_bundle", AsyncMock(return_value={"candles": []})
    )

    async def matrix_with_intermediate_write(service, **_kwargs):
        await service.repository.upsert_page_snapshot_cache(
            cache_key="temporary-alert-input",
            page_type="analysis",
            payload_json={"uncommitted": True},
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            expires_at=now + timedelta(hours=1),
        )
        return {}

    monkeypatch.setattr(IndicatorMatrixService, "get_matrix", matrix_with_intermediate_write)
    monkeypatch.setattr(FinalDecisionService, "build", AsyncMock(return_value={}))

    def fail(*args, **kwargs):
        raise RuntimeError("divergence calculation failed")

    monkeypatch.setattr(DivergenceService, "analyze", fail)
    receipt = await jobs.enqueue_hint(
        PrecomputeHintRequest(
            current_page="alerts",
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            reason="test_failure",
            visible=True,
            candidates=["alerts"],
            priority=3,
        )
    )
    assert len(receipt.queued_keys) == 1
    worker = precompute_worker.PrecomputeWorker()
    assert not await jobs.process_next(
        None, run_task=worker._run_task, save_failure=worker._save_failure
    )
    task = await jobs.task_status(receipt.queued_keys[0])
    assert task.status == "error"
    assert any(
        record.name == "app.services.precompute"
        and "precompute task failed" in record.getMessage()
        and "divergence calculation failed" in record.getMessage()
        for record in caplog.records
    )
    async with manager.session() as session:
        repository = MarketRepository(session)
        assert await repository.get_page_snapshot_cache("temporary-alert-input") is None
        assert not await repository.list_candles("btc-usdt-perp", "1h")
        row = await repository.get_page_snapshot_cache(key)
        assert row is not None
        if had_previous:
            assert row.status == "ready"
            assert row.payload_json == previous
            assert row.snapshot_at.replace(tzinfo=UTC) == now
        else:
            assert row.status == "error" and not row.payload_json
            assert "divergence calculation failed" in row.last_error
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/alerts/bundle?instrument_id=btc-usdt-perp&timeframe=1h"
        )
    assert response.status_code == 200
    body = response.json()
    if had_previous:
        assert body["final_decision"]["marker"] == "previous-published-result"
        assert body["divergence_summary"]["overall"]["tone"] == "bearish"
    else:
        assert body["cache_state"] == "error" and not body["final_decision"]
        assert body["divergence_summary"] is None
