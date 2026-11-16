"""Read existing evidence without waiting for or rebuilding a decision."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints import analysis
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle, PageSnapshotCache
from app.quant.directional import DMI_FORMULA_VERSION
from app.repositories.market_repository import MarketRepository
from app.schemas.market import CandleRead
from app.services.analysis_bundle import AnalysisBundleService, limit_for_view_window
from app.services.page_snapshot_cache import analysis_cache_key

IID = "eth-usdt-perp"


@pytest.fixture
async def evidence_db(tmp_path):
    manager = DatabaseManager()
    manager._engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'evidence.db'}")
    manager._session_factory = async_sessionmaker(manager.engine, expire_on_commit=False)
    await manager.create_schema()
    async with manager.writer_session() as session:
        session.add(
            Instrument(
                instrument_id=IID,
                venue="gateio",
                symbol="ETH_USDT",
                asset_class="perpetual",
                base_ccy="ETH",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.01"),
                lot_size=Decimal("1"),
            )
        )
    try:
        yield manager
    finally:
        await manager.disconnect()


async def seed_candles(manager, count=510):
    origin = datetime(2026, 7, 1, tzinfo=UTC)
    async with manager.writer_session() as session:
        session.add_all(
            [
                MarketCandle(
                    instrument_id=IID,
                    timeframe="4h",
                    ts_open=origin + timedelta(hours=4 * i),
                    open=Decimal(2000 + i),
                    high=Decimal(2004 + i),
                    low=Decimal(1998 + i),
                    close=Decimal(2002 + i),
                    volume=Decimal("1000"),
                    source="fixture:stored",
                )
                for i in range(count)
            ]
        )


@pytest.mark.asyncio
async def test_cold_endpoint_returns_bounded_facts_and_tracked_job_without_heavy_work(
    evidence_db, monkeypatch
):
    await seed_candles(evidence_db)
    queue = AsyncMock(return_value=SimpleNamespace(accepted=1, deduped=0, queued_keys=["eth-4h"]))
    monkeypatch.setattr(analysis.precompute_service, "enqueue_hint", queue)
    refresh = AsyncMock(side_effect=AssertionError("read must not rebuild analysis"))
    monkeypatch.setattr(AnalysisBundleService, "refresh_bundle", refresh)
    async with evidence_db.session() as session:
        bundle = await analysis.get_analysis_bundle(IID, "4h", "default", session, None)
        again = await analysis.get_analysis_bundle(IID, "4h", "default", session, None)
        assert len(bundle.candles) == limit_for_view_window("4h") == 480
        assert bundle.candles[-1].close == Decimal("2511")
        assert bundle.candles[0].close == Decimal("2032")
        assert bundle.data_origin == "stored_candles"
        assert bundle.decision_state == "pending"
        assert bundle.mode is None and bundle.range_state == "NONE"
        assert bundle.final_decision == {} and bundle.core_indicator_series == {}
        assert bundle.source_updated_at == bundle.candles[-1].ts_open
        assert bundle.source_age_seconds > 0 and bundle.status == "missing"
        assert bundle.refresh_task_key == again.refresh_task_key == "eth-4h"
        assert await session.scalar(select(func.count()).select_from(PageSnapshotCache)) == 0
        assert await session.scalar(select(func.count()).select_from(MarketCandle)) == 510
        assert not session.new and not session.dirty
    refresh.assert_not_awaited()
    assert queue.call_args.args[0].priority == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("newer_facts", [False, True])
@pytest.mark.parametrize("expired", [False, True])
async def test_legacy_snapshot_is_retained_complete_even_with_newer_facts(
    evidence_db, newer_facts, expired
):
    await seed_candles(evidence_db, 5)
    key = analysis_cache_key(IID, "4h", limit_for_view_window("4h"))
    async with evidence_db.writer_session() as session:
        rows = await MarketRepository(session).list_candles(IID, "4h", 5)
        candles = [CandleRead.model_validate(row).model_dump(mode="json") for row in rows]
        if newer_facts:
            candles = candles[:-1]
        session.add(
            PageSnapshotCache(
                cache_key=key,
                page_type="analysis",
                instrument_id=IID,
                timeframe="4h",
                payload_json={
                    "candles": candles,
                    "core_indicator_series": {"rsi_14": [62] * len(candles)},
                    "secondary_indicator_series": {"_dmi_formula": DMI_FORMULA_VERSION},
                    "final_decision": {"direction_score": 30},
                },
                status="ready",
                cache_state="fresh",
                expires_at=datetime.now(UTC) + timedelta(days=-1 if expired else 1),
            )
        )
    async with evidence_db.session() as session:
        bundle = await AnalysisBundleService(MarketRepository(session)).get_bundle(IID, "4h")
        assert bundle.data_origin == "snapshot" and len(bundle.candles) == len(candles)
        assert bundle.final_decision == {"direction_score": 30}
        assert bundle.core_indicator_series == {"rsi_14": [62] * len(candles)}
        assert bundle.decision_state == "pending" and bundle.mode is None
        assert bundle.candle_contract_version is None and bundle.cache_state == "stale"
        if newer_facts:
            assert bundle.source_latest_close_at > bundle.candles[-1].ts_open.replace(tzinfo=UTC)
        cached = await MarketRepository(session).get_page_snapshot_cache(key)
        assert cached.payload_json["final_decision"] == {"direction_score": 30}
        assert len(cached.payload_json["candles"]) == len(candles)


@pytest.mark.asyncio
async def test_empty_database_does_not_fabricate_evidence_or_direction(evidence_db):
    async with evidence_db.session() as session:
        bundle = await AnalysisBundleService(MarketRepository(session)).get_bundle(IID, "4h")
        assert bundle.candles == [] and bundle.mark is None
        assert bundle.data_origin == "missing" and bundle.decision_state == "pending"
        assert bundle.mode is None and bundle.range_state == "NONE"
        assert bundle.freshness_state == "missing"


def test_open_candle_revision_invalidates_old_series_without_decimal_rounding():
    stored = {
        "ts_open": "2026-10-12T08:00:00",
        "open": "2500.000",
        "high": "2505",
        "low": "2490",
        "close": "2501.1",
        "volume": "3",
    }
    published = {**stored, "ts_open": "2026-10-12T16:00:00+08:00", "open": "2500"}
    assert not AnalysisBundleService._newer_candles(stored, published)
    published["close"] = "2501.09999999999999999"
    assert AnalysisBundleService._newer_candles(stored, published)
