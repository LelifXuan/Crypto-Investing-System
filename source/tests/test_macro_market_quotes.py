"""Independent price observations cannot borrow a macro vote or another index."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.core.db import db_manager
from app.repositories.market_repository import MarketRepository
from app.services.macro.market_quotes import (
    CONTRACT,
    DXY_KEY,
    DxyQuoteCollector,
    MacroMarketQuotes,
    parse_dxy,
)
from app.services.refresh_jobs import RefreshJobService
from app.workers.research_public import PublicResearchWorker, research_public_worker

NOW = datetime(2026, 10, 29, 6, tzinfo=UTC)
RAW = 'var hq_str_DINIW="13:59:50,102.2,102.3,102.1,1,102,103,101,102.2136,美元指数,2026-10-29";\n'


def test_dxy_primary_source_price_field_and_beijing_clock():
    value, observed = parse_dxy(RAW, now=NOW)
    assert value == Decimal("102.2136")
    assert observed == NOW - timedelta(seconds=10)


def test_small_source_clock_skew_is_preserved_but_unbounded_future_is_rejected():
    value, observed = parse_dxy(RAW.replace("13:59:50", "14:00:02"), now=NOW)
    assert value == Decimal("102.2136") and observed == NOW + timedelta(seconds=2)
    with pytest.raises(ValueError):
        parse_dxy(RAW.replace("13:59:50", "14:01:00"), now=NOW)


@pytest.mark.parametrize(
    "raw",
    [
        RAW.replace("DINIW", "DTWEXBGS"),
        RAW.replace("美元指数", "美元兑人民币"),
        RAW.replace("102.2136", "0"),
        RAW.replace("102.2136", "NaN"),
        RAW.replace("102.2136", "-1"),
        RAW.replace("2026-10-29", "2026-10-30"),
        RAW.replace("2026-10-29", "2026-10-01"),
        RAW.replace("13:59:50", "99:00:00"),
        RAW + "evil();",
        'var hq_str_DINIW="";',
    ],
)
def test_dxy_rejects_wrong_identity_invalid_or_unusable_inputs(raw):
    with pytest.raises(ValueError):
        parse_dxy(raw, now=NOW)


@pytest.fixture
async def quote_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite+aiosqlite:///{(tmp_path / 'quotes.db').as_posix()}"
    )
    await db_manager.disconnect()
    await db_manager.connect()
    await db_manager.create_schema()
    try:
        yield
    finally:
        await db_manager.disconnect()


async def test_collector_dedupe_retry_append_only_lkg_and_outside_writer(quote_db):
    state = {"now": NOW, "raw": RAW}
    gate = asyncio.Event()

    async def fetch():
        assert db_manager._write_lock_holder is None
        await gate.wait()
        if state.get("fail"):
            raise OSError("source offline")
        return state["raw"]

    service = DxyQuoteCollector(db_manager, clock=lambda: state["now"], fetch=fetch)
    jobs = RefreshJobService()
    try:
        a, b = await service.refresh_if_due(jobs), await service.refresh_if_due(jobs)
        assert a.job_id == b.job_id
        gate.set()
        assert (await jobs.wait(a.job_id, timeout_seconds=3)).status == "success"
        assert await service.refresh_if_due(jobs) is None
        state["now"] += timedelta(minutes=5)
        assert (
            await jobs.wait((await service.refresh_if_due(jobs)).job_id, timeout_seconds=3)
        ).status == "success"
        async with db_manager.session() as session:
            rows = await MarketRepository(session).list_indicator_observations(
                indicator_key=DXY_KEY
            )
            assert len(rows) == 1
            identity = rows[0].observation_id
        state["now"] += timedelta(minutes=5)
        state["fail"] = True
        assert (
            await jobs.wait((await service.refresh_if_due(jobs)).job_id, timeout_seconds=3)
        ).status == "failed"
        assert await service.refresh_if_due(jobs) is None
        state["now"] += timedelta(minutes=1)
        state["fail"] = False
        state["raw"] = RAW.replace("102.2136", "102.2301")
        assert (
            await jobs.wait((await service.refresh_if_due(jobs)).job_id, timeout_seconds=3)
        ).status == "success"
        async with db_manager.session() as session:
            repo = MarketRepository(session)
            rows = await repo.list_indicator_observations(indicator_key=DXY_KEY)
            assert len(rows) == 2
            assert (await repo.latest_observation(DXY_KEY)).value_num == Decimal("102.2301")
            assert next(r for r in rows if r.observation_id == identity).value_num == Decimal(
                "102.2136"
            )
            assert await repo.list_latest_observations_by_key(category="macro") == []
    finally:
        await jobs.shutdown()


def repository():
    return SimpleNamespace(
        latest_observation=AsyncMock(
            return_value=SimpleNamespace(
                value_num=Decimal("102.2136"),
                observation_ts=NOW - timedelta(seconds=10),
                source_provider="sina_forex",
                source_ref="sina_forex:DINIW",
                value_json={"observation_contract": CONTRACT},
            )
        ),
        list_candles=AsyncMock(
            return_value=[
                SimpleNamespace(
                    close=Decimal("4036.123456789123456789"),
                    ts_open=NOW.replace(hour=0),
                    source="gateio",
                )
            ]
        ),
    )


async def test_gold_reuses_exact_candle_scope_and_no_legacy_dollar_proxy():
    repo = repository()
    dollar, gold = await MacroMarketQuotes(repo).read(now=NOW)
    repo.latest_observation.assert_awaited_once_with(DXY_KEY)
    repo.list_candles.assert_awaited_once_with("xaut-usdt-perp", "1d", limit=1)
    assert gold.value_num == Decimal("4036.123456789123456789")
    assert gold.time_basis == "日K起点" and gold.unit == "USDT"
    assert gold.source_ref == "gateio:XAUT_USDT:1d"
    assert not dollar.is_scored and not gold.is_scored
    assert dollar.status == gold.status == "ok"


@pytest.mark.parametrize("failed", ["dxy", "gold", "both"])
async def test_reading_sources_fail_independently_without_zero_or_enqueue(failed):
    repo = repository()
    if failed in {"dxy", "both"}:
        repo.latest_observation.side_effect = OSError("quote unavailable")
    if failed in {"gold", "both"}:
        repo.list_candles.side_effect = OSError("candle unavailable")
    dxy, gold = await MacroMarketQuotes(repo).read(now=NOW)
    assert (dxy.value_num is None) == (failed in {"dxy", "both"})
    assert (gold.value_num is None) == (failed in {"gold", "both"})


async def test_old_quotes_preserve_original_clocks_and_reject_wrong_dollar_product():
    repo = repository()
    dxy, gold = await MacroMarketQuotes(repo).read(now=NOW + timedelta(days=4))
    assert dxy.status == gold.status == "stale"
    assert dxy.observation_ts == NOW - timedelta(seconds=10)
    repo.latest_observation.return_value.source_ref = "fred:DTWEXBGS"
    repo.latest_observation.return_value.value_num = Decimal("121.3")
    dxy, gold = await MacroMarketQuotes(repo).read(now=NOW)
    assert dxy.value_num is None and gold.value_num is not None


def test_default_public_worker_collects_without_enabling_all_indicator_sources():
    assert research_public_worker.collect_market_quotes
    assert not PublicResearchWorker().collect_market_quotes


async def test_source_regression_cannot_replace_the_published_quote(quote_db):
    state = {"raw": RAW}
    collector = DxyQuoteCollector(
        db_manager, clock=lambda: NOW, fetch=AsyncMock(side_effect=lambda: state["raw"])
    )
    await collector.sync()
    state["raw"] = RAW.replace("13:59:50", "13:58:00")
    with pytest.raises(ValueError, match="regressed"):
        await collector.sync()
    async with db_manager.session() as session:
        repo = MarketRepository(session)
        rows = await repo.list_indicator_observations(indicator_key=DXY_KEY)
        assert len(rows) == 1 and rows[0].value_num == Decimal("102.2136")


async def test_fresh_macro_cache_is_independent_from_quote_and_get_remains_read_only(
    quote_db, monkeypatch
):
    import httpx

    from app.api.v1.endpoints import monitoring
    from app.services.cache_registry import macro_overview_cache_key
    from app.services.macro import market_quotes
    from app.services.macro_overview import MacroOverviewService

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(market_quotes, "datetime", Clock)
    await DxyQuoteCollector(db_manager, clock=lambda: NOW, fetch=AsyncMock(return_value=RAW)).sync()
    async with db_manager.writer_session() as session:
        repo = MarketRepository(session)
        overview = await MacroOverviewService(repo).build_overview(now=NOW)
        await repo.upsert_page_snapshot_cache(
            cache_key=macro_overview_cache_key(),
            page_type="macro",
            payload_json={"overview": overview.model_dump(mode="json")},
            status="ready",
            cache_state="fresh",
            snapshot_at=NOW - timedelta(hours=1),
            expires_at=NOW + timedelta(days=365),
        )
    monkeypatch.setattr(
        httpx.AsyncClient,
        "request",
        AsyncMock(side_effect=AssertionError("GET must not fetch sources")),
    )
    monkeypatch.setattr(
        monitoring.precompute_service,
        "enqueue_hint",
        AsyncMock(side_effect=AssertionError("fresh macro must not enqueue")),
    )
    async with db_manager.session() as session:
        result = await monitoring.get_macro_overview(session=session, _=None)
        assert result.market_observations[0].value_num == Decimal("102.2136")
        assert result.market_observations[1].value_num is None
        assert result.layers == overview.layers and result.total_score is None
        assert result.snapshot_at == NOW - timedelta(hours=1)
        assert not session.new and not session.dirty and not session.deleted


async def test_public_worker_runs_the_quote_scheduler_and_respects_external_read_switch(
    monkeypatch,
):
    from app.workers import research_public

    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_public_worker_enabled", True)
    monkeypatch.setattr(research_public, "PUBLIC_SOURCES", {})
    receipt = SimpleNamespace(job_id="dxy-job", status="queued")
    source = SimpleNamespace(refresh_if_due=AsyncMock(return_value=receipt))
    worker = PublicResearchWorker(
        SimpleNamespace(database=None, documents=None),
        macro_service=SimpleNamespace(view=AsyncMock(return_value=SimpleNamespace(sources=[]))),
        market_quote_service=source,
        collect_market_quotes=True,
        collect_staking=False,
        collect_withdrawals=False,
    )
    assert await worker.run_once() == [receipt]
    monkeypatch.setattr(settings, "research_external_reads_enabled", False)
    assert await worker.run_once() == []
    assert source.refresh_if_due.await_count == 1
