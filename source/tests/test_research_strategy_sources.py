"""Real minimal SQLite publications and archived inputs drive qualification."""

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_research_strategy_levels import parameters

from app.core.db import DatabaseManager
from app.db.models.eventing import EventOutbox, EventStore
from app.db.models.market import PageSnapshotCache
from app.repositories.research_documents import ResearchDocumentStore
from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_strategy_sources import StrategyPriceFilters, StrategySourceSelection
from app.services.research_price import analyze_history
from app.services.research_publication import PRICE_EVENT, ResearchPublicationService
from app.services.research_strategy_sources import project_strategy_sources

END = datetime(2026, 10, 20, tzinfo=timezone.utc)
READ = END + timedelta(minutes=15)


@pytest.fixture
async def publications(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'source.db'}")
    async with engine.begin() as connection:
        for model in (EventStore, EventOutbox, PageSnapshotCache):
            await connection.run_sync(lambda conn, table=model.__table__: table.create(conn))
    database = DatabaseManager()
    database._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    service = ResearchPublicationService(database, ResearchDocumentStore(tmp_path / "documents"))
    yield service
    await engine.dispose()


async def publish(service, timeframe, *, count=None, asset="BTC"):
    series = ResearchSeries(asset=asset, product="SPOT", timeframe=timeframe)
    count = count or (2500 if timeframe == "4h" else 800)
    end = int((END - datetime(1970, 1, 1, tzinfo=timezone.utc)).total_seconds()) * 1000
    candles = []
    for index in range(count):
        price = Decimal(100) + Decimal(index) / 50
        candles.append(
            dict(
                ts_open=end - (count - index) * series.duration_ms,
                open=str(price),
                high=str(price + 1),
                low=str(price - 1),
                close=str(price),
                volume="10",
                quote_volume="1000",
                closed=True,
            )
        )
    history = ResearchHistory(
        series=series,
        candles=tuple(candles),
        received_at=END,
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )
    body = history.model_dump_json().encode()
    snapshot = ResearchPriceSnapshot(
        snapshot_id="research-price:" + hashlib.sha256(body).hexdigest(),
        published_at=END + timedelta(seconds=1),
        history_document=service.documents.put(body),
        analysis=analyze_history(history, now=END),
    )
    async with service.database.writer_session() as session:
        session.add(
            EventStore(
                event_id=snapshot.snapshot_id,
                event_type=PRICE_EVENT,
                schema_version=1,
                source="okx",
                partition_key=f"research-price:{series.key}",
                ts_event=END,
                ts_ingest=END + timedelta(seconds=1),
                payload=snapshot.model_dump(mode="json"),
            )
        )
    return snapshot


def selection(trigger, primary, **changes):
    body = dict(
        series=trigger.analysis.series,
        snapshot_id=trigger.snapshot_id,
        primary_snapshot_id=primary.snapshot_id,
        window_days=14,
        as_of=READ,
    )
    return StrategySourceSelection.model_validate(body | changes)


def filters(**changes):
    body = dict(
        require_trigger_alignment=True,
        maximum_price_lag_bars=0,
        range_midrank_max="0.2",
        true_range_midrank_max="0.2",
        quote_volume_equal_window_ratio_min="1",
    )
    return StrategyPriceFilters.model_validate(body | changes)


async def test_archive_reconstruction_full_filters_and_ingest_clock_are_read_only(publications):
    trigger, primary = await publish(publications, "4h"), await publish(publications, "1d")
    before = None
    async with publications.database.session_factory() as session:
        before = await session.scalar(select(func.count()).select_from(EventStore))
    result = await project_strategy_sources(
        publications,
        selection(trigger, primary),
        filters(),
        parameters(family="compression_breakout", confirmation_closes=2),
        direction="long",
        now=READ,
    )
    assert result.status == "price_qualified" and result.blockers == ()
    assert set(result.checks.values()) == {"pass"}
    assert result.formation.lower == result.compression.low
    assert result.formation.upper == result.compression.high
    assert result.formation.atr == trigger.analysis.atr_14
    assert result.formation.source_known_at == END + timedelta(seconds=1)
    assert result.formation.price_input_hash == trigger.analysis.input_hash
    assert result.formation.compression_eligibility == "eligible"
    assert result.primary_systems.confirmed and result.trigger_systems.confirmed
    assert (
        result.auxiliary_qualification == "not_evaluated" and result.execution_authority == "none"
    )
    async with publications.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == before
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_baseline_does_not_silently_inherit_missing_compression_reference(publications):
    trigger = await publish(publications, "4h", count=200)
    primary = await publish(publications, "1d")
    selected, registered = selection(trigger, primary), filters(require_trigger_alignment=False)
    baseline = await project_strategy_sources(
        publications, selected, registered, parameters(), direction="long", now=READ
    )
    assert baseline.status == "price_qualified"
    assert baseline.formation.compression_eligibility == "unknown"
    compressed = await project_strategy_sources(
        publications,
        selected,
        registered,
        parameters(family="compression_breakout", confirmation_closes=2),
        direction="long",
        now=READ,
    )
    assert compressed.status == "unavailable"
    assert compressed.checks["compression_range_width"] == "unavailable"
    assert compressed.checks["compression_quote_volume"] == "unavailable"
    assert compressed.formation.lower == baseline.formation.lower


async def test_stale_prices_and_opposite_primary_alignment_block_research_candidate(publications):
    trigger, primary = await publish(publications, "4h"), await publish(publications, "1d")
    result = await project_strategy_sources(
        publications,
        selection(trigger, primary),
        filters(),
        parameters(),
        direction="short",
        now=READ,
    )
    assert result.status == "price_blocked"
    assert "primary_ema_vegas_direction_mismatch" in result.blockers
    stale = await project_strategy_sources(
        publications,
        selection(trigger, primary),
        filters(),
        parameters(),
        direction="long",
        now=READ + timedelta(days=2),
    )
    assert stale.status == "price_blocked"
    assert {"primary_price_stale", "trigger_price_stale"} <= set(stale.blockers)
    assert stale.formation is not None  # Preserve explanatory geometry without approval.


async def test_wrong_scope_and_not_yet_known_root_do_not_borrow_other_prices(publications):
    trigger, primary = (
        await publish(publications, "4h"),
        await publish(publications, "1d", asset="ETH"),
    )
    result = await project_strategy_sources(
        publications,
        selection(trigger, primary),
        filters(),
        parameters(),
        direction="long",
        now=READ,
    )
    assert result.status == "price_blocked" and result.formation is None
    assert result.blockers == ("price_root_scope_mismatch",)
    result = await project_strategy_sources(
        publications,
        selection(trigger, primary, as_of=END - timedelta(seconds=1)),
        filters(),
        parameters(),
        direction="long",
        now=READ,
    )
    assert result.status == "unavailable" and result.formation is None


async def test_corrupt_stored_derived_atr_is_detected_against_actual_archive(publications):
    trigger, primary = await publish(publications, "4h"), await publish(publications, "1d")
    async with publications.database.writer_session() as session:
        row = await session.get(EventStore, trigger.snapshot_id)
        payload = dict(row.payload)
        payload["analysis"] = dict(payload["analysis"], atr_14="999")
        row.payload = payload  # Deliberate corruption fixture, never production behavior.
    result = await project_strategy_sources(
        publications,
        selection(trigger, primary),
        filters(),
        parameters(),
        direction="long",
        now=READ,
    )
    assert result.status == "unavailable" and result.formation is None
    assert result.checks["archive_reconstruction"] == "unavailable"


def test_source_selection_rejects_client_supplied_geometry():
    with pytest.raises(ValidationError):
        StrategySourceSelection.model_validate(
            dict(
                series=dict(asset="BTC", product="SPOT", timeframe="4h"),
                snapshot_id="research-price:" + "a" * 64,
                primary_snapshot_id="research-price:" + "b" * 64,
                window_days=14,
                as_of=READ,
                lower="1",
                atr="0.1",
            )
        )
