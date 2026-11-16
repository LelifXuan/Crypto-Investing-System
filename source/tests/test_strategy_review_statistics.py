"""Review statistics distinguish missing outcomes and match their full identity."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import DatabaseManager
from app.core.review_observation_schema import migrate as migrate_review_observation
from app.db.models.instrument import Instrument
from app.db.models.market import (
    MarketCandle,
    StrategySignal,
    StrategySignalOutcome,
    StrategySignalReviewObservation,
)
from app.main import create_app
from app.repositories.market_repository import MarketRepository
from app.schemas.strategy import StrategyReviewRead
from app.services.strategy_signal.observation_evidence import validated_candles
from app.services.strategy_signal.outcome_engine import StrategyOutcomeEngine
from app.services.strategy_signal.review_engine import ReviewEngine


@pytest.fixture
async def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'review.db').as_posix()}"
    )
    database = DatabaseManager()
    await database.connect()
    await database.create_schema()
    try:
        yield database
    finally:
        await database.disconnect()


def signal(key, when, timeframe="1h"):
    return StrategySignal(
        signal_key=key,
        signal_type="market_strategy_signal",
        instrument_id="btc-usdt-perp",
        timeframe=timeframe,
        signal_ts=when,
        direction="long",
        signal_state="LONG_TRIGGERED",
    )


def outcome(key, when, status, *, timeframe="1h", instrument="btc-usdt-perp", payload=None):
    return StrategySignalOutcome(
        signal_key=key,
        signal_type="market_strategy_signal",
        instrument_id=instrument,
        timeframe=timeframe,
        signal_ts=when,
        direction="long",
        outcome_status=status,
        payload_json=payload or {},
    )


@pytest.mark.asyncio
async def test_empty_review_has_undefined_rates_and_openapi_documents_nullable_metrics(manager):
    async with manager.session() as session:
        review = await ReviewEngine(MarketRepository(session)).build_review(update_outcomes=False)
    summary = review["summary"]
    assert summary["sample_status"] == "insufficient_sample"
    assert summary["closed_signals"] == 0
    for field in ("tp1_hit_rate", "stop_hit_rate", "expectation_match_rate", "avg_mfe", "avg_mae"):
        assert summary[field] is None
    assert review["review_warnings"]
    assert StrategyReviewRead.model_validate(review).model_dump(mode="json")["summary"] == summary
    schema = create_app(enable_lifespan=False).openapi()["components"]["schemas"]
    assert {
        item.get("type")
        for item in schema["StrategyReviewSummary"]["properties"]["tp1_hit_rate"]["anyOf"]
    } == {"number", "null"}


@pytest.mark.asyncio
async def test_counts_and_rates_distinguish_pending_insufficient_ambiguous_and_unknown(
    manager, monkeypatch
):
    monkeypatch.setattr(StrategyOutcomeEngine, "is_verified_observation", lambda *args: True)
    now = datetime(2024, 1, 1, tzinfo=UTC)
    states = {
        "win": "tp1_hit",
        "loss": "stop_hit",
        "active": "active",
        "insufficient": "insufficient_data",
        "ambiguous": "tp1_hit",
        "unknown": "unrecognized_status",
        "pending": None,
    }
    async with manager.writer_session() as session:
        for key, status in states.items():
            session.add(signal(key, now))
            if status is not None:
                metadata = {"hit_order": "ambiguous_same_bar"} if key == "ambiguous" else None
                observed = outcome(key, now, status, payload=metadata)
                if key == "ambiguous":
                    observed.stop_hit_first = True
                    observed.take_profit_hit_first = True
                session.add(observed)
        await session.flush()
        review = await ReviewEngine(MarketRepository(session)).build_review(update_outcomes=False)
    summary = review["summary"]
    assert summary["statistics_version"] == "strategy-review-statistics-v2"
    assert summary["metrics_scope"] == "signal_diagnostic_not_trade_pnl"
    assert summary["total_signals"] == 7
    assert summary["closed_signals"] == 2
    assert summary["active_signals"] == 1
    assert summary["pending_signals"] == 1
    assert summary["insufficient_data_signals"] == 1
    assert summary["ambiguous_signals"] == 1
    assert summary["unverified_signals"] == 0
    assert summary["unknown_outcome_signals"] == 1
    assert summary["tp1_hit_rate"] == summary["stop_hit_rate"] == 50
    assert summary["expectation_match_rate"] == 50
    assert review["by_outcome"]["ambiguous"] == 1
    ambiguous = next(row for row in review["latest_records"] if row["signal_key"] == "ambiguous")
    assert ambiguous["outcome_status"] == "ambiguous"
    assert ambiguous["hit_ambiguous"] is True
    assert ambiguous["stop_hit_first"] is None
    assert ambiguous["take_profit_hit_first"] is None
    assert any("不代表实际成交或账户盈亏" in warning for warning in review["review_warnings"])


@pytest.mark.asyncio
async def test_review_does_not_attach_another_timeframe_or_clock_to_same_signal_key(
    manager, monkeypatch
):
    monkeypatch.setattr(StrategyOutcomeEngine, "is_verified_observation", lambda *args: True)
    now = datetime(2024, 1, 1, tzinfo=UTC)
    async with manager.writer_session() as session:
        session.add(signal("reused", now))
        session.add(outcome("reused", now, "tp1_hit"))
        session.add(outcome("reused", now, "stop_hit", timeframe="4h"))
        session.add(outcome("reused", now + timedelta(hours=1), "stop_hit"))
        session.add(
            outcome("reused", now + timedelta(hours=2), "stop_hit", instrument="eth-usdt-perp")
        )
        await session.flush()
        review = await ReviewEngine(MarketRepository(session)).build_review(update_outcomes=False)
    assert review["summary"]["closed_signals"] == 1
    assert review["summary"]["tp1_hit_rate"] == 100
    assert review["latest_records"][0]["outcome_status"] == "tp1_hit"


def observation_signal(when):
    item = signal("observation", when)
    item.entry_price = Decimal("100.000000000000000001")
    item.stop_loss_price = Decimal("90")
    item.take_profit_price = Decimal("110")
    item.metadata_json = {}
    return item


def candle_rows(when, *, source="gateio", count=24):
    first = when.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return [
        SimpleNamespace(
            candle_id=index + 1,
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            ts_open=first + timedelta(hours=index),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100.5"),
            volume=Decimal("1"),
            source=source,
        )
        for index in range(count)
    ]


@pytest.mark.asyncio
async def test_verified_observation_freezes_exact_inputs_and_uses_only_24_closed_bars():
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    candles = candle_rows(when, count=25)
    candles[-1].high = Decimal("120")  # Outside the frozen 24-bar window.
    repo = SimpleNamespace(list_candles_filtered=AsyncMock(return_value=candles))
    engine = StrategyOutcomeEngine(repo)
    result = await engine.build_outcome_for_signal(item)
    assert result.outcome_status == "window_expired"
    assert result.entry_ref_price == Decimal("100.000000000000000001")
    evidence = result.payload_json["observation_evidence"]
    assert len(evidence["candles"]) == 24
    assert evidence["source"] == "gateio"
    assert evidence["actual_fill_proven"] is False
    assert evidence["fees_and_slippage"] == "not_included"
    assert engine.is_verified_observation(item, result)
    assert result.return_1 == Decimal("0.00500000")
    result.return_1 += Decimal("0.1")
    assert not engine.is_verified_observation(item, result)
    result.return_1 -= Decimal("0.1")
    evidence["candles"][0]["close"] = "100.75"
    assert not engine.is_verified_observation(item, result)
    result.payload_json = []
    assert not engine.is_verified_observation(item, result)


@pytest.mark.asyncio
async def test_waiting_signal_is_not_assumed_to_have_filled():
    item = observation_signal(datetime(2024, 1, 1, 0, 20, tzinfo=UTC))
    item.signal_state = "WAIT_LONG_CONFIRMATION"
    repo = SimpleNamespace(list_candles_filtered=AsyncMock())
    assert await StrategyOutcomeEngine(repo).build_outcome_for_signal(item) is None
    repo.list_candles_filtered.assert_not_awaited()


def test_gaps_invalid_prices_multiple_sources_and_forming_bar_are_not_valid_evidence():
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    rows = candle_rows(when)
    future = when + timedelta(days=3)
    assert len(validated_candles(item, rows, as_of=future)) == 24
    assert not validated_candles(item, rows[:10] + rows[11:], as_of=future)
    assert not validated_candles(item, rows + candle_rows(when, source="other"), as_of=future)
    rows[5].high = Decimal("98")
    assert not validated_candles(item, rows, as_of=future)
    rows[5].high = Decimal("101")
    assert not validated_candles(item, rows, as_of=when + timedelta(hours=24))


@pytest.mark.asyncio
async def test_legacy_outcome_is_preserved_and_separate_posthoc_result_is_reviewed(manager):
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    old = outcome(item.signal_key, when, "tp1_hit")
    async with manager.writer_session() as session:
        session.add_all([item, old])
        await session.flush()
        repo = MarketRepository(session)
        repo.list_candles_filtered = AsyncMock(return_value=candle_rows(when))
        result = await StrategyOutcomeEngine(repo).update_signal_outcomes()
        review = await ReviewEngine(repo).build_review(update_outcomes=False)
        assert result["updated"] == 1
        assert old.outcome_status == "tp1_hit" and old.payload_json == {}
        assert review["summary"]["unverified_signals"] == 0
        assert review["summary"]["tp1_hit_rate"] == 0
        record = review["latest_records"][0]
        assert record["outcome_status"] == "window_expired"
        assert record["legacy_unverified_original_status"] == "tp1_hit"
        assert record["observation_basis"] == "posthoc_price_estimate_not_account_pnl"
        assert any("事后估算" in warning for warning in review["review_warnings"])
        assert (await StrategyOutcomeEngine(repo).update_signal_outcomes())["updated"] == 0
    async with manager.session() as session:
        assert await session.scalar(select(func.count()).select_from(StrategySignalOutcome)) == 1
        assert (
            await session.scalar(select(func.count()).select_from(StrategySignalReviewObservation))
            == 1
        )
        persisted_old = (await session.execute(select(StrategySignalOutcome))).scalar_one()
        assert persisted_old.outcome_status == "tp1_hit" and persisted_old.payload_json == {}


@pytest.mark.asyncio
async def test_unverified_legacy_result_stays_unverified_without_complete_history(manager):
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    old = outcome(item.signal_key, when, "tp1_hit")
    async with manager.writer_session() as session:
        session.add_all([item, old])
        await session.flush()
        repo = MarketRepository(session)
        repo.list_candles_filtered = AsyncMock(return_value=candle_rows(when, count=10))
        result = await StrategyOutcomeEngine(repo).update_signal_outcomes()
        review = await ReviewEngine(repo).build_review(update_outcomes=False)
        assert result["updated"] == 0
        assert old.outcome_status == "tp1_hit" and old.payload_json == {}
        assert review["summary"]["unverified_signals"] == 1
        assert review["summary"]["tp1_hit_rate"] is None
        assert review["latest_records"][0]["unverified_original_status"] == "tp1_hit"


@pytest.mark.asyncio
async def test_missing_versioned_table_keeps_old_review_and_reports_migration(manager):
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    async with manager.writer_session() as session:
        session.add_all([item, outcome(item.signal_key, when, "tp1_hit")])
    async with manager.engine.begin() as connection:
        await connection.run_sync(StrategySignalReviewObservation.__table__.drop)
    async with manager.writer_session() as session:
        repo = MarketRepository(session)
        result = await StrategyOutcomeEngine(repo).update_signal_outcomes()
        review = await ReviewEngine(repo).build_review(update_outcomes=False)
    assert result["status"] == "migration_required"
    assert result["updated"] == 0
    assert review["summary"]["unverified_signals"] == 1
    assert any("数据表缺失或结构不匹配" in warning for warning in review["review_warnings"])


@pytest.mark.asyncio
async def test_conflicting_review_table_is_not_used_for_new_observations(manager):
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    async with manager.writer_session() as session:
        session.add_all([item, outcome(item.signal_key, when, "tp1_hit")])
    async with manager.engine.begin() as connection:
        await connection.exec_driver_sql(
            "CREATE UNIQUE INDEX review_bad_constraint "
            "ON strategy_signal_review_observation (observation_version)"
        )
    async with manager.writer_session() as session:
        repo = MarketRepository(session)
        repo.list_candles_filtered = AsyncMock(return_value=candle_rows(when))
        result = await StrategyOutcomeEngine(repo).update_signal_outcomes()
        review = await ReviewEngine(repo).build_review(update_outcomes=False)
    assert result["status"] == "migration_required"
    assert result["updated"] == 0
    assert review["summary"]["unverified_signals"] == 1
    assert any("数据表缺失或结构不匹配" in warning for warning in review["review_warnings"])


@pytest.mark.asyncio
async def test_verified_old_observation_is_not_duplicated(manager):
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    async with manager.writer_session() as session:
        session.add(item)
        await session.flush()
        repo = MarketRepository(session)
        repo.list_candles_filtered = AsyncMock(return_value=candle_rows(when))
        engine = StrategyOutcomeEngine(repo)
        legacy = await engine.build_outcome_for_signal(item)
        session.add(legacy)
        await session.flush()
        assert (await engine.update_signal_outcomes())["updated"] == 0
        review = await ReviewEngine(repo).build_review(update_outcomes=False)
        assert review["summary"]["closed_signals"] == 1
        assert review["summary"]["unverified_signals"] == 0
        assert (
            await session.scalar(select(func.count()).select_from(StrategySignalReviewObservation))
            == 0
        )


@pytest.mark.asyncio
async def test_published_observation_is_not_overwritten_and_tampering_is_excluded(manager):
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    rows = candle_rows(when)
    rows[0].high = Decimal("111")
    async with manager.writer_session() as session:
        session.add(item)
        await session.flush()
        repo = MarketRepository(session)
        repo.list_candles_filtered = AsyncMock(return_value=rows)
        engine = StrategyOutcomeEngine(repo)
        assert (await engine.update_signal_outcomes())["updated"] == 1
        review = await ReviewEngine(repo).build_review(update_outcomes=False)
        assert review["summary"]["closed_signals"] == 1
        assert review["summary"]["tp1_hit_rate"] == 100
        assert (await engine.update_signal_outcomes())["updated"] == 0
        stored = await engine._get_versioned_observation(item)
        stored.return_1 = Decimal("99")
        await session.flush()
        assert (await engine.update_signal_outcomes())["updated"] == 0
        review = await ReviewEngine(repo).build_review(update_outcomes=False)
        assert review["summary"]["unverified_signals"] == 1
        assert review["summary"]["tp1_hit_rate"] is None


@pytest.mark.asyncio
async def test_real_sqlite_candles_publish_an_auditable_observation(manager):
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    rows = candle_rows(when)
    rows[0].high = Decimal("111")
    instrument = Instrument(
        instrument_id="btc-usdt-perp",
        venue="gateio",
        symbol="BTC_USDT",
        asset_class="crypto",
        base_ccy="BTC",
        quote_ccy="USDT",
        settle_ccy="USDT",
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.001"),
    )
    async with manager.writer_session() as session:
        session.add(instrument)
        session.add(item)
        await session.flush()
        session.add_all(
            [
                MarketCandle(
                    **{
                        field: getattr(row, field)
                        for field in (
                            "instrument_id",
                            "timeframe",
                            "ts_open",
                            "open",
                            "high",
                            "low",
                            "close",
                            "volume",
                            "source",
                        )
                    }
                )
                for row in rows
            ]
        )
        await session.flush()
        assert (await StrategyOutcomeEngine(MarketRepository(session)).update_signal_outcomes())[
            "updated"
        ] == 1
    async with manager.session() as session:
        review = await ReviewEngine(MarketRepository(session)).build_review(update_outcomes=False)
    assert review["summary"]["sample_status"] == "descriptive_only"
    assert review["summary"]["closed_signals"] == 1
    assert review["summary"]["tp1_hit_rate"] == 100
    assert review["summary"]["unverified_signals"] == 0


@pytest.mark.asyncio
async def test_offline_migration_replays_real_candles_without_rewriting_legacy_result(manager):
    when = datetime(2024, 1, 1, 0, 20, tzinfo=UTC)
    item = observation_signal(when)
    rows = candle_rows(when)
    rows[0].high = Decimal("111")
    instrument = Instrument(
        instrument_id="btc-usdt-perp",
        venue="gateio",
        symbol="BTC_USDT",
        asset_class="crypto",
        base_ccy="BTC",
        quote_ccy="USDT",
        settle_ccy="USDT",
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.001"),
    )
    async with manager.writer_session() as session:
        session.add_all([instrument, item, outcome(item.signal_key, when, "stop_hit")])
        session.add_all(
            [
                MarketCandle(
                    **{
                        field: getattr(row, field)
                        for field in (
                            "instrument_id",
                            "timeframe",
                            "ts_open",
                            "open",
                            "high",
                            "low",
                            "close",
                            "volume",
                            "source",
                        )
                    }
                )
                for row in rows
            ]
        )
    database_path = Path(manager.engine.url.database)
    async with manager.engine.begin() as connection:
        await connection.run_sync(StrategySignalReviewObservation.__table__.drop)
    await manager.disconnect()
    assert migrate_review_observation(database_path)["status"] == "migration_required"
    assert migrate_review_observation(database_path, apply=True)["applied"] is True
    await manager.connect()
    async with manager.writer_session() as session:
        repo = MarketRepository(session)
        assert (await StrategyOutcomeEngine(repo).update_signal_outcomes())["updated"] == 1
    async with manager.session() as session:
        old = (await session.execute(select(StrategySignalOutcome))).scalar_one()
        current = (await session.execute(select(StrategySignalReviewObservation))).scalar_one()
        review = await ReviewEngine(MarketRepository(session)).build_review(update_outcomes=False)
    assert old.outcome_status == "stop_hit" and old.payload_json == {}
    assert current.outcome_status == "tp1_hit"
    assert review["latest_records"][0]["legacy_unverified_original_status"] == "stop_hit"
    assert review["summary"]["metrics_scope"] == "signal_diagnostic_not_trade_pnl"
    assert any("事后估算" in warning for warning in review["review_warnings"])
