"""Native listing anchors, bounded reads and cache identity for reference charts."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_precompute import precompute_db as precompute_db

from app.core.config import settings
from app.core.db import db_manager
from app.integrations.okx_research import OKXResearchClient, ResearchSourceError
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services import precompute
from app.services.analysis_bundle import AnalysisBundleService, AnalysisInputUnavailable
from app.services.market_data_bundle import market_bundle_cache_key
from app.services.okx_market_candles import chart_history_connections, fetch_okx_spot_candles
from app.services.recent_chart_inputs import ChartInputReceipt
from app.services.us_stock_references import ensure_us_stock_references, stock_listing_bar_ms


def row(stamp, closed="1", price="10"):
    return [str(stamp), "10", "11", "9", price, "2", "2", "20", closed]


def stock(asset):
    symbol = asset + "-USDT"
    return SimpleNamespace(
        instrument_id=symbol.lower(),
        symbol=symbol,
        venue="OKX",
        base_ccy=asset,
        quote_ccy="USDT",
        settle_ccy="USDT",
        metadata_json={"okx": {"instId": symbol, "product_type": "spot"}},
    )


@pytest.mark.parametrize(
    ("asset", "bar", "date"),
    [
        ("XMU", "1D", "2026-07-15T16:00Z"),
        ("XAMD", "1D", "2026-07-15T16:00Z"),
        ("XNVDA", "1D", "2026-07-15T16:00Z"),
        ("XWDC", "1D", "2026-08-19T16:00Z"),
        ("XANT", "1D", "2026-11-19T16:00Z"),
        ("XANT", "1W", "2026-11-15T16:00Z"),
        ("XANT", "1Mutc", "2026-11-01T00:00Z"),
        ("XANT", "4H", "2026-11-19T16:00Z"),
        ("XANT", "1H", "2026-11-19T18:00Z"),
    ],
)
def test_stock_anchor_calendar(asset, bar, date):
    inst = stock(asset)
    stamp = stock_listing_bar_ms(inst.instrument_id, inst.symbol, bar)
    assert stamp == int(datetime.fromisoformat(date).timestamp()) * 1000
    assert stock_listing_bar_ms("xqqq-usdt", inst.symbol, bar) is None
    assert stock_listing_bar_ms(inst.instrument_id, inst.symbol, "1Dutc") is None


@pytest.mark.parametrize("case", ["chart", "archive", "bounded", "later", "forming", "conflict"])
async def test_listing_stop_needs_exact_closed_anchor_and_checks_whole_page(monkeypatch, case):
    inst = stock("XANT")
    anchor = 1795104000000
    calls = []

    async def get(self, path, params):
        calls.append(params)
        if "after" in params:
            return {"data": []}
        rows = [row(anchor + 86400000)]
        if case != "later":
            rows.append(row(anchor, "0" if case == "forming" else "1"))
        if case == "conflict":
            rows.append(row(anchor, price="11"))
        return {"data": rows}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    if case == "archive":
        await fetch_okx_spot_candles(inst, "1d", 500)
    else:
        async with chart_history_connections():
            if case == "conflict":
                with pytest.raises(ResearchSourceError, match="conflicting"):
                    await fetch_okx_spot_candles(inst, "1d", 500)
                return
            await fetch_okx_spot_candles(inst, "1d", 500, from_ts=1 if case == "bounded" else None)
    assert len(calls) == (1 if case == "chart" else 2)


async def test_default_stock_hourly_is_not_a_full_bucket_or_exhaustion(precompute_db, monkeypatch):
    await ensure_us_stock_references(db_manager)
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    bars = [row(int((now - i * timedelta(hours=1)).timestamp()) * 1000) for i in range(1, 1501)]
    calls = []

    async def get(self, path, params):
        calls.append(params)
        after = int(params.get("after", 2**62))
        return {"data": [b for b in bars if int(b[0]) < after][:300]}

    monkeypatch.setattr(OKXResearchClient, "_get", get)
    iid = "xamd-usdt"
    async with db_manager.session() as session:
        service = AnalysisBundleService(MarketRepository(session))
        prepared = await service.prepare_inputs(iid, "1h")
        assert len(calls) == 3 and len(prepared.candles) == 721 and prepared.limit == 1000
        receipt = ChartInputReceipt.capture(prepared)
        assert receipt and not receipt.exhausted
        assert await receipt.read(AsyncMock(), iid, "1h", 1000) is None
        with pytest.raises(AnalysisInputUnavailable, match="scope"):
            await service.refresh_bundle(iid, "1h", "long", prepared_inputs=prepared)
        with pytest.raises(AnalysisInputUnavailable, match="scope"):
            await service.refresh_bundle(
                iid, "1h", prepared_inputs=replace(prepared, provider_limit=100)
            )
    async with db_manager.writer_session() as session:
        repo = MarketRepository(session)
        result = await AnalysisBundleService(repo).refresh_bundle(
            iid, "1h", prepared_inputs=prepared
        )
        assert len(result.candles) == 720 and result.publication_id
        assert (
            await repo.get_computed_dataset_cache(market_bundle_cache_key(iid, "1h", 1000)) is None
        )
    calls.clear()
    async with db_manager.session() as session:
        service = AnalysisBundleService(MarketRepository(session))
        long = await service.prepare_inputs(iid, "1h", "long")
        assert len(calls) == 5 and long.provider_limit is None and len(long.candles) == 1500


@pytest.mark.parametrize(
    ("symbol", "period", "age", "accepted"),
    [
        ("xmu-usdt", "1h", 40, 1),
        ("xmu-usdt", "1h", 4, 0),
        ("xmu-usdt", "4h", 40, 0),
        ("btc-usdt-perp", "1h", 40, 0),
    ],
)
async def test_completed_job_before_stock_hour_cannot_mask_next_close(
    monkeypatch, symbol, period, age, accepted
):
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(settings, "precompute_min_seconds_between_same_key", 120)
    monkeypatch.setattr(
        precompute, "time", SimpleNamespace(time=lambda: 3610, monotonic=lambda: 500)
    )
    service = precompute.PrecomputeService()
    req = PrecomputeHintRequest(
        current_page="analysis",
        instrument_id=symbol,
        timeframe=period,
        view_window="default",
        reason="analysis_bundle_read_refresh",
        visible=True,
        candidates=["analysis"],
        priority=3,
    )
    task = service._planner.build_tasks(req)[0]
    service._last_seen_at[task.dedupe_key] = 500 - age
    result = await service.enqueue_hint(req)
    assert result.accepted == accepted
    assert (await service.enqueue_hint(req)).accepted == 0
    assert len(service._queue) == accepted
