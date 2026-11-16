"""A chip-structure read does not create dataset cache rows."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import ComputedDatasetCache, MarketCandle
from app.repositories.market_repository import MarketRepository
from app.services.chip_structure import ChipStructureService


@pytest.mark.asyncio
async def test_chip_fallback_reads_local_candles_without_publishing_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'read.db').as_posix()}"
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
            for index in range(25):
                session.add(
                    MarketCandle(
                        instrument_id="btc-usdt-perp",
                        timeframe="1h",
                        ts_open=datetime(2026, 10, 1, tzinfo=UTC) + timedelta(hours=index),
                        open=Decimal("10"),
                        high=Decimal("12"),
                        low=Decimal("9"),
                        close=Decimal("11"),
                        volume=Decimal("5"),
                        source="test",
                    )
                )
        # The held gate models another writer while the ordinary HTTP read runs.
        async with manager.writer_session():
            async with manager.session() as reader:
                payload = await ChipStructureService(MarketRepository(reader)).analyze(
                    "btc-usdt-perp", "1h"
                )
                assert payload["availability_state"] == "low_confidence"
        async with manager.session() as reader:
            count = await reader.scalar(select(func.count()).select_from(ComputedDatasetCache))
        assert count == 0
    finally:
        await manager.disconnect()
