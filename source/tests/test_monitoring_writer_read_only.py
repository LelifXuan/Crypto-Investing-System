"""Adapted from preserved stash: two live monitoring reads under a held writer gate."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_writer_api_boundary import owned_api as owned_api

from app.db.models.market import MarketEvent
from app.repositories.market_repository import MarketRepository
from app.services.cache_registry import macro_overview_cache_key, monitoring_dashboard_cache_key


@pytest.mark.asyncio
async def test_published_monitoring_reads_do_not_wait_for_writer(owned_api):
    manager, app = owned_api
    now = datetime.now(UTC)
    macro = {
        "regime_key": "neutral",
        "regime_label_cn": "中性",
        "regime_summary": "缓存观测",
        "policy_score": 50,
        "inflation_score": 50,
        "growth_score": 50,
        "liquidity_score": 50,
        "data_completeness": {"percent": 75, "effective_count": 3, "total_count": 4},
    }
    async with manager.writer_session() as session:
        repository = MarketRepository(session)
        for key, page, payload in (
            (macro_overview_cache_key(), "macro", {"overview": macro}),
            (
                monitoring_dashboard_cache_key("btc-usdt-perp", "1d"),
                "monitoring",
                {"macro_overview": macro},
            ),
        ):
            await repository.upsert_page_snapshot_cache(
                cache_key=key,
                page_type=page,
                payload_json=payload,
                status="ready",
                cache_state="fresh",
                snapshot_at=now,
                data_ts=now,
                source_updated_at=now,
                expires_at=now + timedelta(hours=1),
            )
    async with manager.writer_session() as writer:
        writer.add(
            MarketEvent(
                event_id="uncommitted",
                category="news",
                title="fixture",
                source="test",
                reliability="high",
                ts_event=now,
            )
        )
        await writer.flush()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for path in ("macro-overview", "dashboard"):
                response = await asyncio.wait_for(
                    client.get(f"/api/v1/monitoring/{path}"), timeout=3
                )
                assert response.status_code == 200, response.text
                result = response.json()
                overview = result if path == "macro-overview" else result["macro_overview"]
                assert overview["data_completeness"]["percent"] == 75
