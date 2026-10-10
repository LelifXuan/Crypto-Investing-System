"""Current chip facade contract; replaces tests for removed TimeframeSnapshot."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.db import Base
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.repositories.market_repository import MarketRepository
from app.services.chip_structure import ChipStructureService


@pytest.mark.asyncio
@pytest.mark.parametrize("change,direction", [(1, "bullish"), (-1, "bearish"), (0, "neutral")])
async def test_price_proxy_never_grants_futures_permission(monkeypatch, change, direction):
    service = ChipStructureService(SimpleNamespace())

    async def no_structure(*args):
        return None

    async def candles(*args):
        return [SimpleNamespace(close=Decimal(100 + change * i)) for i in range(25)]

    monkeypatch.setattr(service, "_real_structure_payload", no_structure)
    monkeypatch.setattr(service, "_load_candles", candles)
    payload = await service.analyze("btc-usdt-perp", "1h")
    assert payload["direction_label"] == direction
    assert payload["availability_state"] == "low_confidence"
    assert payload["evidence_quality"] == "proxy_only"
    assert payload["allow_futures_long"] is False
    assert payload["futures_allocation_pct_max"] == 0
    assert payload["capital_ceiling_pct"] <= 5


@pytest.mark.asyncio
async def test_structure_evidence_has_priority_over_price_proxy(monkeypatch):
    from app.services import chip_structure

    snapshot = SimpleNamespace(
        model_dump=lambda **kw: {
            "overall": {"overall_bias": "bearish", "overall_score": 72, "overall_confidence": 75}
        }
    )

    class CachedStructure:
        def __init__(self, repository):
            pass

        async def get_bundle(self, *args, **kwargs):
            return SimpleNamespace(snapshot=snapshot, cache_state="fresh")

    service = ChipStructureService(SimpleNamespace())

    async def unexpected_candles(*args):
        pytest.fail("published structure must take precedence over proxy candles")

    monkeypatch.setattr(chip_structure, "StructureSnapshotService", CachedStructure)
    monkeypatch.setattr(service, "_load_candles", unexpected_candles)
    payload = await service.analyze("btc-usdt-perp", "1h")
    assert payload["availability_state"] == "ready"
    assert payload["evidence_quality"] == "structure_snapshot"
    assert payload["direction_score"] == -72
    assert payload["direction_permission"] == "observe_only"
    assert payload["position_multiplier"] == 0


@pytest.mark.asyncio
async def test_empty_database_and_minimal_candles_keep_availability_distinct(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'chip.db').as_posix()}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add(
                Instrument(
                    instrument_id="btc-usdt-perp",
                    venue="test",
                    symbol="BTC_USDT",
                    asset_class="crypto",
                    base_ccy="BTC",
                    quote_ccy="USDT",
                    settle_ccy="USDT",
                    tick_size=Decimal("0.1"),
                    lot_size=Decimal("0.001"),
                )
            )
            await session.commit()
            service = ChipStructureService(MarketRepository(session))
            missing = await service.analyze("btc-usdt-perp", "1h")
            assert missing["availability_state"] == "missing"
            assert missing["risk_score"] is None
            assert missing["recommended_action_v2"] == "unavailable"
            start = datetime(2026, 1, 1, tzinfo=UTC)
            session.add_all(
                [
                    MarketCandle(
                        instrument_id="btc-usdt-perp",
                        timeframe="1h",
                        ts_open=start + timedelta(hours=i),
                        open=Decimal(100 + i),
                        high=Decimal(101 + i),
                        low=Decimal(99 + i),
                        close=Decimal(100 + i),
                        volume=Decimal("10"),
                        source="test",
                    )
                    for i in range(25)
                ]
            )
            await session.commit()
            available = await service.analyze("btc-usdt-perp", "1h")
            assert available["availability_state"] in {"ready", "low_confidence"}
            assert available["risk_score"] is not None
            assert available["allow_futures_long"] is False
    finally:
        await engine.dispose()
