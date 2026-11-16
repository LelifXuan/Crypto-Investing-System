"""Disabled warmup must prevent actual work, not just set a configuration flag."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app import main
from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import SupplyEventCalendarNode


@pytest.mark.asyncio
async def test_disabled_startup_warmup_does_not_enqueue_or_fetch(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'owned.db'}")
    monkeypatch.setattr(settings, "local_auto_bootstrap_enabled", True)
    monkeypatch.setattr(settings, "local_bootstrap_warmup_enabled", False)
    monkeypatch.setattr(settings, "worker_profile", "none")
    monkeypatch.setattr(settings, "auto_create_schema", True)
    monkeypatch.setattr(main, "init_network", lambda: None)
    fetch = AsyncMock(side_effect=AssertionError("disabled warmup fetched market data"))
    enqueue = AsyncMock(side_effect=AssertionError("disabled warmup queued precompute work"))
    monkeypatch.setattr(main, "warm_local_market_data", fetch)
    monkeypatch.setattr(main.precompute_service, "enqueue_hint", enqueue)
    await db_manager.disconnect()
    try:
        async with main.lifespan(main.create_app(enable_lifespan=False)):
            await asyncio.sleep(0.05)
            fetch.assert_not_awaited()
            enqueue.assert_not_awaited()
            async with db_manager.session_factory() as session:
                count = await session.scalar(
                    select(func.count()).select_from(SupplyEventCalendarNode)
                )
                assert count == 0, "bootstrap must not invent a supply schedule"
    finally:
        await db_manager.disconnect()
