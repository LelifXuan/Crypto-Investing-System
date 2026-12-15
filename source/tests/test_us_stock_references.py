"""Offline checks for reference-only OKX stock token charts."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from test_precompute import precompute_db as precompute_db

from app.api.v1.endpoints import (
    analysis,
    bootstrap,
    market_prices,
    strategy,
    structure,
    trading_workspace,
)
from app.core.config import settings
from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.db.models.market import IndicatorMonitoringPolicy, IndicatorRefreshPolicy
from app.integrations.okx_research import OKXResearchClient
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services import spot_quote
from app.services.data_freshness import expected_closed_bar_ts
from app.services.precompute import PrecomputeService, PrecomputeTaskPlanner
from app.services.strategy_unified.opportunity_scanner import SCAN_INSTRUMENT_IDS
from app.services.trading_workspace.instrument_universe import ACTIVE_REGISTRATIONS
from app.services.us_stock_references import US_STOCK_IDS, ensure_us_stock_references
from app.workers.precompute_worker import PrecomputeWorker


async def test_demo_seed_and_reseed_do_not_schedule_stock_strategy_policies(precompute_db):
    for _ in range(2):
        async with db_manager.writer_session() as session:
            result = await bootstrap.seed_demo_data(session)
            assert result["instrument_id"] == "btc-usdt-perp"
    async with db_manager.session() as session:
        instruments = await MarketRepository(session).list_instruments()
        assert US_STOCK_IDS <= {i.instrument_id for i in instruments}
        for model in (IndicatorMonitoringPolicy, IndicatorRefreshPolicy):
            rows = await session.scalars(select(model.instrument_id))
            assert set(rows).isdisjoint(US_STOCK_IDS)


async def test_existing_catalog_upgrades_once_without_overwriting_customizations(precompute_db):
    await ensure_us_stock_references(db_manager)
    async with db_manager.writer_session() as session:
        stock = await session.get(Instrument, "xmu-usdt")
        stock.metadata_json = {**stock.metadata_json, "custom": True}
    await ensure_us_stock_references(db_manager)
    async with db_manager.session() as session:
        instruments = await MarketRepository(session).list_instruments()
        assert {i.instrument_id for i in instruments} == US_STOCK_IDS | {"btc-usdt-perp"}
        assert len(instruments) == 6
        for i in instruments:
            if i.instrument_id == "btc-usdt-perp":
                assert i.venue == "GATEIO"
                continue
            assert i.asset_class == "SPOT" and i.venue == "OKX" and i.margin_model == "NONE"
            assert i.symbol == i.instrument_id.upper() == f"{i.base_ccy}-USDT"
            assert i.metadata_json["okx"] == {"product_type": "spot", "instId": i.symbol}
            assert i.tick_size == Decimal("0.01")
            assert i.lot_size == Decimal("0.000001" if i.base_ccy in {"XMU", "XAMD"} else "0.00001")
            if i.base_ccy == "XMU":
                assert i.metadata_json["custom"]


@pytest.mark.parametrize("iid", sorted(US_STOCK_IDS))
async def test_reference_cannot_become_workspace_scan_strategy_or_alert(iid):
    assert iid not in SCAN_INSTRUMENT_IDS
    assert iid not in {r.instrument_id for r in ACTIVE_REGISTRATIONS}
    for market in ("crypto", "traditional"):
        assert await trading_workspace._instrument_contract(object(), market, iid) is None
        versions = await trading_workspace.read_workspace_versions(
            market=market, instrument_id=iid, session=object()
        )
        assert versions["capabilities"]["crypto"]["reason"] == "reference_only_instrument"
        assert versions["capabilities"][market]["daily"] is False
        with pytest.raises(HTTPException, match="reference_only_instrument"):
            await trading_workspace.read_workspace_opportunities(
                market=market, horizon="daily", instrument_id=iid, session=object()
            )
    with pytest.raises(HTTPException, match="reference_only_instrument"):
        strategy._instrument(iid.upper())
    planner = PrecomputeTaskPlanner()
    for page in ("market-analysis", "market-structure", "strategy", "monitoring"):
        for candidates in ([], ["alerts", "strategy_unified", "market_context"]):
            tasks = planner.build_tasks(
                PrecomputeHintRequest(
                    current_page=page, instrument_id=iid.upper(), candidates=candidates
                )
            )
            assert bool(tasks) == page.startswith("market-")
            assert all(
                t.instrument_id == iid and t.page_type in {"analysis", "structure"} for t in tasks
            )


async def test_ticker_is_last_trade_never_a_financial_mark(precompute_db, monkeypatch):
    await ensure_us_stock_references(db_manager)
    quotes = spot_quote.SpotQuoteService()
    stamp = str(int(datetime.now(UTC).timestamp()) * 1000)

    async def get(self, path, params):
        assert path == "/api/v5/market/ticker" and params == {"instId": "XWDC-USDT"}
        return {"data": [{"instId": "XWDC-USDT", "last": "91.012345678901234567", "ts": stamp}]}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    async with db_manager.session() as session:
        assert (
            await market_prices.get_latest_quote("xwdc-usdt", True, session, quotes=quotes)
        ).state == "updating"
        await quotes._tasks["xwdc-usdt"]
        quote = await market_prices.get_latest_quote("xwdc-usdt", False, session, quotes=quotes)
        assert quote.price_kind == "last" and quote.source == "okx:spot.ticker"
        assert quote.price == Decimal("91.012345678901234567")
        assert await market_prices.get_latest_mark("xwdc-usdt", True, False, session) is None
        assert await MarketRepository(session).latest_mark("xwdc-usdt") is None
    await quotes.shutdown()


@pytest.mark.parametrize(
    ("timeframe", "bar", "count"), [("1d", "1D", 23), ("1w", "1W", 3), ("30d", "1Mutc", 1)]
)
async def test_cold_short_history_publishes_only_real_closed_bars(
    precompute_db, monkeypatch, timeframe, bar, count
):
    await ensure_us_stock_references(db_manager)
    iid = "xant-usdt"
    offset = timedelta(hours=0 if timeframe == "30d" else 8)
    end = expected_closed_bar_ts(timeframe, now=datetime.now(UTC) + offset) - offset
    if timeframe == "30d":
        opens = [end, (end - timedelta(days=1)).replace(day=1)]
    else:
        step = timedelta(days=1 if timeframe == "1d" else 7)
        opens = [end - step * i for i in range(count + 1)]

    async def get(self, path, params):
        assert path == "/api/v5/market/history-candles"
        assert params["bar"] == bar and params["instId"] == "XANT-USDT"
        rows = [
            [
                str(int(t.timestamp()) * 1000),
                "101",
                "120",
                "97",
                "103.01",
                "20",
                "0",
                "2060",
                "0" if i == 0 else "1",
            ]
            for i, t in enumerate(opens)
        ]
        return {"code": "0", "data": [] if "after" in params else rows}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    monkeypatch.setattr(settings, "precompute_enabled", True)
    queue = PrecomputeService()
    for endpoint in (analysis, structure):
        monkeypatch.setattr(endpoint, "precompute_service", queue)
    async with db_manager.session() as session:
        a = await analysis.get_analysis_bundle(iid, timeframe, "default", session)
        s = await structure.get_structure_bundle(iid, timeframe, True, 220, session)
        assert a.refresh_task_key and s.refresh_task_key
        keys = (a.refresh_task_key, s.refresh_task_key)
    monkeypatch.setattr(queue, "_cpu_is_idle", lambda: True)
    while await queue.process_next(None, run_task=PrecomputeWorker()._execute_once):
        pass
    for key in keys:
        assert (await queue.task_status(key)).status == "completed"
    async with db_manager.session() as session:
        a = await analysis.get_analysis_bundle(iid, timeframe, "default", session)
        s = await structure.get_structure_bundle(iid, timeframe, True, 220, session)
        assert a.publication_id and a.asset_class == "stock"
        assert a.input_metadata["bars"] == count
        assert a.mark is None and a.contract_snapshot == {} and a.final_decision == {}
        assert s.snapshot.instrument_id == iid
        for bundle in (a, s):
            assert len(bundle.candles) == count
            assert all(
                c.source == "okx:history-candles" and c.instrument_id == iid for c in bundle.candles
            )
            assert bundle.candles[-1].close == Decimal("103.01")
        assert not await MarketRepository(session).list_candles("btc-usdt-perp", timeframe)
