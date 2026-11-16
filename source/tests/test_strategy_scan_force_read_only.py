"""A manual refresh must not wait for or write through the SQLite writer."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from app.api import dependencies
from app.api.v1.endpoints import strategy
from app.core.config import settings
from app.core.db import DatabaseManager
from app.main import create_app
from app.repositories.market_repository import MarketRepository
from app.services.cache_registry import strategy_scan_cache_key
from app.services.refresh_jobs import RefreshJobService
from app.services.strategy_signal.rule_version import SCAN_RULE_VERSION
from app.services.strategy_unified import opportunity_scanner, scan_refresh
from app.workers.precompute_worker import precompute_worker


@pytest.mark.asyncio
async def test_force_refresh_reads_old_publication_while_writer_is_occupied(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'scan.db'}")
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    monkeypatch.setattr(strategy, "db_manager", manager)
    monkeypatch.setattr(dependencies, "db_manager", manager)
    monkeypatch.setattr(
        opportunity_scanner, "scan_inputs_newer_than_scan", AsyncMock(return_value=False)
    )
    calls = []

    def ensure(payload, *, force=False):
        calls.append(force)
        return {**payload, "cache_meta": {**payload["cache_meta"], "refresh_job": {"job_id": "j"}}}

    monkeypatch.setattr(strategy, "ensure_scan_refresh", ensure)
    now = datetime.now(UTC)
    payload = {
        "instruments": ["btc-usdt-perp"],
        "matrix": [{"instrument_id": "btc-usdt-perp", "cache_state": "fresh", "qualified": False}],
        "ranked": [],
        "cache_meta": {"input_snapshot_at": now.isoformat(), "rule_version": SCAN_RULE_VERSION},
    }
    try:
        async with manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key=strategy_scan_cache_key(),
                page_type="strategy_scan",
                payload_json=payload,
                status="ready",
                cache_state="fresh",
                snapshot_at=now,
                data_ts=now,
                expires_at=now + timedelta(minutes=5),
            )
        async with manager.writer_session():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(enable_lifespan=False)),
                base_url="http://testserver",
            ) as client:
                response = await asyncio.wait_for(
                    client.get("/api/v1/strategy/scan?force=true"), timeout=3
                )
        assert response.status_code == 200, response.text
        assert response.json()["cache_meta"]["refresh_job"]["job_id"] == "j"
        assert response.json()["matrix"] == payload["matrix"]
        assert calls == [True]
        async with manager.session() as session:
            row = await MarketRepository(session).get_page_snapshot_cache(strategy_scan_cache_key())
            assert row.payload_json == payload
    finally:
        await manager.disconnect()


@pytest.mark.asyncio
async def test_force_refresh_tracks_background_job_and_reads_its_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'scan.db'}")
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    monkeypatch.setattr(strategy, "db_manager", manager)
    monkeypatch.setattr(dependencies, "db_manager", manager)
    monkeypatch.setattr(
        opportunity_scanner, "scan_inputs_newer_than_scan", AsyncMock(return_value=False)
    )
    jobs = RefreshJobService()
    monkeypatch.setattr(scan_refresh, "refresh_job_service", jobs)
    monkeypatch.setattr(scan_refresh, "_attempts", {})
    release = asyncio.Event()
    now = datetime.now(UTC)
    old = {
        "instruments": ["btc-usdt-perp"],
        "matrix": [
            {
                "instrument_id": "btc-usdt-perp",
                "cache_state": "fresh",
                "qualified": False,
                "direction": "LONG",
            }
        ],
        "ranked": [],
        "cache_meta": {"input_snapshot_at": now.isoformat(), "rule_version": SCAN_RULE_VERSION},
    }
    new = {
        **old,
        "matrix": [{**old["matrix"][0], "direction": "WAIT"}],
    }

    async def publish(payload):
        async with manager.writer_session() as session:
            await MarketRepository(session).upsert_page_snapshot_cache(
                cache_key=strategy_scan_cache_key(),
                page_type="strategy_scan",
                payload_json=payload,
                status="ready",
                cache_state="fresh",
                snapshot_at=now,
                data_ts=now,
                expires_at=now + timedelta(minutes=5),
            )

    async def build():
        await release.wait()
        return {}

    def enqueue(instrument, *, reason):
        assert reason == "scan_missing_input"
        return jobs.enqueue(scope="test_unified", dedupe_key=instrument, operation=build)

    monkeypatch.setattr(scan_refresh, "enqueue_unified_rebuild", enqueue)
    monkeypatch.setattr(precompute_worker, "_refresh_scan_cache", lambda: publish(new))
    try:
        await publish(old)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(enable_lifespan=False)),
            base_url="http://testserver",
        ) as client:
            response = await client.get("/api/v1/strategy/scan?force=true")
            assert response.status_code == 200
            assert response.json()["matrix"] == old["matrix"]
            job_id = response.json()["cache_meta"]["refresh_job"]["job_id"]
            assert jobs.status(job_id).status in {"queued", "running"}
            async with manager.session() as session:
                row = await MarketRepository(session).get_page_snapshot_cache(
                    strategy_scan_cache_key()
                )
                assert row.payload_json == old
            release.set()
            result = await jobs.wait(job_id, timeout_seconds=10)
            assert result.status == "success"
            updated = await client.get("/api/v1/strategy/scan")
            assert updated.status_code == 200
            assert updated.json()["matrix"] == new["matrix"]
    finally:
        release.set()
        await jobs.shutdown()
        await manager.disconnect()
