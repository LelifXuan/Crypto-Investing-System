"""Audit facts and their publication must not survive a failed transaction."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import StrategyDecision
from app.repositories.market_repository import MarketRepository
from app.services.strategy_unified.shadow_validation import ShadowValidationService
from app.services.strategy_unified.unified_service import UnifiedStrategyService


def decision_arguments():
    return {
        "instrument": "btc-usdt-perp",
        "snapshot": {"price": "100"},
        "active_state": {},
        "trade_decision": {"status": "WAIT", "side": "NONE"},
        "shadow_resolution": {"permission": "observe", "tactical_direction": "NEUTRAL"},
        "signals": [],
        "cross_validation": {},
        "active_confidence": 0,
        "shadow_confidence": 0,
    }


@pytest.mark.asyncio
async def test_partial_audit_is_rolled_back_when_second_write_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'audit.db').as_posix()}"
    )
    manager = DatabaseManager()
    await manager.connect()
    await manager.create_schema()
    try:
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
                    contract_multiplier=Decimal("1"),
                    margin_model="NONE",
                    metadata_json={},
                )
            )
        calls = []
        with pytest.raises(ValueError, match="second audit failed"):
            async with manager.writer_session() as session:
                repo = MarketRepository(session)
                original = repo.add_strategy_decision

                async def fail_second(value):
                    calls.append(value)
                    if len(calls) == 2:
                        raise ValueError("second audit failed")
                    return await original(value)

                monkeypatch.setattr(repo, "add_strategy_decision", fail_second)
                await UnifiedStrategyService(repo)._persist_decision_facts(**decision_arguments())
        assert len(calls) == 2
        async with manager.session() as session:
            assert await session.scalar(select(func.count()).select_from(StrategyDecision)) == 0
        assert not manager._write_lock.locked()
    finally:
        await manager.disconnect()


@pytest.mark.asyncio
async def test_shadow_read_database_failure_is_not_reported_as_collecting(monkeypatch):
    error = OperationalError("select", {}, RuntimeError("database locked"))
    monkeypatch.setattr(ShadowValidationService, "build_report", AsyncMock(side_effect=error))
    repository = SimpleNamespace(
        list_strategy_decisions=AsyncMock(), list_strategy_decision_outcomes=AsyncMock()
    )
    with pytest.raises(OperationalError):
        await UnifiedStrategyService(repository)._shadow_validation_summary("btc-usdt-perp")
