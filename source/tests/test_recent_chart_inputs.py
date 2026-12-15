"""Cross-page chart reads reuse only proven, committed and unchanged closes."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_okx_workspace_refresh import okx_catalog as okx_catalog
from test_okx_workspace_refresh import raw_rows
from test_precompute import precompute_db as precompute_db

from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import MarketCandle
from app.integrations.gateio import GateIOPublicClient, GateMarketCandle
from app.integrations.okx_research import OKXResearchClient
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.analysis_bundle import AnalysisBundleService
from app.services.market_candle_refresh import PreparedCandleRefresh
from app.services.precompute import PrecomputeService
from app.services.recent_chart_inputs import ChartInputReceipt
from app.services.structure import StructureSnapshotService
from app.services.us_stock_references import ensure_us_stock_references
from app.workers import precompute_worker as module

BTC = "btc-usdt-perp"
GOLD = "xaut-usdt"


def hint(page, iid=BTC, *, reason=None):
    return PrecomputeHintRequest(
        current_page=page,
        instrument_id=iid,
        timeframe="1d",
        candidates=[page],
        visible=True,
        reason=reason
        or ("structure_bundle_read" if page == "structure" else "analysis_bundle_read_refresh"),
        priority=2,
    )


@pytest.fixture
def charts(monkeypatch):
    jobs = PrecomputeService()
    monkeypatch.setattr(settings, "precompute_enabled", True)
    monkeypatch.setattr(jobs, "_cpu_is_idle", lambda: True)
    monkeypatch.setattr(module, "precompute_service", jobs)
    return jobs, module.PrecomputeWorker()


@pytest.fixture
def gate(monkeypatch):
    calls = []

    async def provider(*_, **kwargs):
        assert db_manager._writer_owner is None
        calls.append(kwargs["limit"])
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        weekly = kwargs["interval"] == "1w"
        start = today - timedelta(days=today.weekday()) if weekly else today
        step = timedelta(days=7 if weekly else 1)
        return [
            GateMarketCandle(
                ts_open=start - i * step,
                open=Decimal("100"),
                high=Decimal("120"),
                low=Decimal("90"),
                close=Decimal("119" if i == 0 else 100 + len(calls)),
                volume=Decimal("12.34"),
                source="gateio:futures.candlesticks",
            )
            for i in reversed(range(kwargs["limit"]))
        ]

    monkeypatch.setattr(GateIOPublicClient, "get_futures_candles", provider)
    return calls


async def run(charts, request):
    jobs, worker = charts
    key = (await jobs.enqueue_hint(request)).queued_keys[0]
    assert await jobs.process_next(None, run_task=worker._run_task)
    assert (await jobs.task_status(key)).status == "completed"


async def archived():
    async with db_manager.session() as session:
        rows = await MarketRepository(session).list_candles(BTC, "1d", 500)
        return [(r.ts_open, r.close, r.created_at, r.closed_confirmed_at) for r in rows]


@pytest.mark.asyncio
async def test_gate_forming_bar_never_reused_or_confirmed_and_manual_fetches(
    precompute_db, charts, gate
):
    await run(charts, hint("analysis"))
    original = await archived()
    assert original[-1][3] is None
    await run(charts, hint("structure"))
    assert gate == [500] and await archived() == original
    async with db_manager.session() as session:
        result = await StructureSnapshotService(MarketRepository(session)).get_bundle(
            BTC, "1d", candles_limit=220
        )
        assert len(result.candles) == 220 and result.candles[-1].close == 101
    await run(charts, hint("structure", reason="structure_manual_refresh"))
    assert gate == [500, 240]
    assert (await archived())[-2][1] == 102


@pytest.mark.asyncio
async def test_smaller_window_cannot_satisfy_larger_gate_request(precompute_db, charts, gate):
    await run(charts, hint("structure"))
    await run(charts, hint("analysis"))
    assert gate == [240, 500]
    async with db_manager.session() as session:
        result = await AnalysisBundleService(MarketRepository(session)).get_bundle(BTC, "1d")
        assert len(result.candles) == 420 and result.candles[-1].close == 102


@pytest.mark.asyncio
@pytest.mark.parametrize("n,expected", [(150, 2), (240, 3)])
async def test_short_okx_window_requires_proof_of_exhaustion(
    okx_catalog, charts, monkeypatch, n, expected
):
    calls = []

    async def provider(self, path, params):
        calls.append(params)
        assert params["bar"] == "1D"
        return {"data": raw_rows("1d", n) if "after" not in params else []}

    monkeypatch.setattr(OKXResearchClient, "_get", provider)
    await run(charts, hint("structure", GOLD))
    await run(charts, hint("analysis", GOLD))
    assert len(calls) == expected
    assert "after" in calls[-1]
    async with db_manager.session() as session:
        bundle = await AnalysisBundleService(MarketRepository(session)).get_bundle(GOLD, "1d")
        assert len(bundle.candles) == n and bundle.publication_id
        assert bundle.candles[-1].ts_open.hour == 16
        assert bundle.candles[-1].close == Decimal("3722.123456789123456789")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["edit", "mapping", "confirmation", "expired", "delete"])
async def test_archive_change_or_expiry_invalidates_receipt(precompute_db, charts, gate, case):
    await run(charts, hint("analysis"))
    jobs, worker = charts
    key = (BTC, "1d")
    page, receipt = worker._chart_reads[key]
    async with db_manager.writer_session() as session:
        repo = MarketRepository(session)
        row = (await repo.list_candles(BTC, "1d", 10))[0]
        if case == "edit":
            row.volume += 1
        if case == "delete":
            await session.delete(row)
        if case == "confirmation":
            row.closed_confirmed_at = None
        if case == "mapping":
            inst = await repo.get_instrument(BTC)
            inst.metadata_json = {
                "gateio": {"product_type": "futures", "contract": "ETH_USDT", "settle": "usdt"}
            }
        if case == "expired":
            worker._chart_reads[key] = (page, replace(receipt, expires=datetime.now(UTC)))
    task = jobs._planner.build_tasks(hint("structure"))[0]
    assert not await worker._reuse_chart_read(task)
    assert gate == [500]


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["queued", "running", "commit"])
async def test_manual_join_is_sticky_and_requires_provider(
    precompute_db, charts, gate, monkeypatch, when
):
    jobs, worker = charts
    await run(charts, hint("analysis"))
    auto = hint("structure")
    manual = hint("structure", reason="structure_manual_refresh")
    await jobs.enqueue_hint(auto)

    async def join():
        assert (await jobs.enqueue_hint(manual)).status == "deduped"
        assert (await jobs.enqueue_hint(auto)).status == "deduped"

    original = jobs._execute_task
    executions = []

    async def execute(repo, task, **kwargs):
        executions.append(task.reason)
        if when == "running" and len(executions) == 1:
            await join()
        await original(repo, task, **kwargs)
        if when == "commit" and len(executions) == 1:
            await join()

    monkeypatch.setattr(jobs, "_execute_task", execute)
    if when == "queued":
        await join()
    assert await jobs.process_next(None, run_task=worker._run_task)
    assert gate == [500, 240]
    assert executions[-1] == "structure_manual_refresh"
    assert (await archived())[-2][1] == 102


@pytest.mark.asyncio
async def test_boundary_during_publish_rolls_back_and_reacquires(
    precompute_db, charts, gate, monkeypatch
):
    jobs, worker = charts
    await run(charts, hint("analysis"))
    original = jobs._execute_task
    expired = False

    async def execute(repo, task, **kwargs):
        nonlocal expired
        if expired:
            assert await repo.get_page_snapshot_cache(task.cache_key) is None
        await original(repo, task, **kwargs)
        expired = True

    monkeypatch.setattr(jobs, "_execute_task", execute)
    monkeypatch.setattr(ChartInputReceipt, "current", lambda self, now: not expired)
    await run(charts, hint("structure"))
    assert gate == [500, 240]


@pytest.mark.parametrize("native", [True, False])
def test_calendar_deadline_has_no_grace_and_rejects_wrong_phase(native):
    start = datetime(2026, 12, 13, 15 if native else 23, 59, 59, tzinfo=UTC)
    boundary = start + timedelta(seconds=1)
    row = MarketCandle(
        instrument_id=GOLD if native else BTC,
        timeframe="1d",
        ts_open=boundary - timedelta(days=2),
        open=Decimal("110"),
        high=Decimal("112"),
        low=Decimal("108"),
        close=Decimal("111"),
        volume=Decimal("1"),
        source="okx:history-candles" if native else "gateio:futures.candlesticks",
    )
    prepared = PreparedCandleRefresh(
        row.instrument_id,
        "1d",
        240,
        (row,),
        {},
        ("okx:spot" if native else "futures", "symbol", "usdt"),
        start,
    )
    receipt = ChartInputReceipt.capture(prepared)
    assert receipt.current(start) and not receipt.current(boundary)
    row.ts_open += timedelta(hours=8)
    assert ChartInputReceipt.capture(prepared) is None


@pytest.mark.asyncio
async def test_parent_reuses_only_its_own_committed_weekly_window(precompute_db, charts, gate):
    weekly = hint("analysis").model_copy(update={"timeframe": "1w"})
    await run(charts, weekly)
    await run(charts, hint("structure"))
    assert gate == [500, 240]  # A weekly receipt cannot supply the daily chart.
    parent = hint("structure", reason="structure_larger_timeframe").model_copy(
        update={"timeframe": "1w", "current_page": "market-structure", "priority": 4}
    )
    await run(charts, parent)
    assert gate == [500, 240]
    async with db_manager.session() as session:
        bundle = await StructureSnapshotService(MarketRepository(session)).get_bundle(
            BTC, "1w", candles_limit=220
        )
        assert len(bundle.candles) == 220
        assert bundle.candles[-1].close == 101 and bundle.candles[-1].ts_open.weekday() == 0
        assert bundle.freshness_state == "fresh"


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["structure_manual_refresh", "startup_critical_snapshot"])
async def test_parent_join_does_not_relax_provider_requirement(precompute_db, charts, gate, reason):
    await run(charts, hint("analysis"))
    jobs, worker = charts
    key = (await jobs.enqueue_hint(hint("structure", reason=reason))).queued_keys[0]
    joined = await jobs.enqueue_hint(hint("structure", reason="structure_larger_timeframe"))
    assert joined.status == "deduped"
    assert await jobs.process_next(None, run_task=worker._run_task)
    assert (await jobs.task_status(key)).status == "completed"
    assert gate == [500, 240]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "period, reason, expected",
    [
        ("1d", "structure_bundle_read", 2),
        ("1w", "structure_larger_timeframe", 2),
        ("1d", "structure_manual_refresh", 4),
    ],
)
async def test_stock_matrix_commit_can_supply_one_structure_read(
    precompute_db, charts, monkeypatch, period, reason, expected
):
    await ensure_us_stock_references(db_manager)
    calls = []
    iid = "xwdc-usdt"

    async def provider(self, path, params):
        assert params["instId"] == "XWDC-USDT" and params["bar"] == period.upper()
        assert db_manager._writer_owner is None
        calls.append(params)
        return {"data": raw_rows(period, 17) if "after" not in params else []}

    monkeypatch.setattr(OKXResearchClient, "_get", provider)
    warmup = hint("analysis", iid, reason="analysis_matrix_idle_warmup").model_copy(
        update={"timeframe": period, "visible": False}
    )
    await run(charts, warmup)
    jobs, worker = charts
    key = (iid, period)
    receipt = worker._chart_reads[key][1]
    assert receipt.exhausted and receipt.count == 17
    # Simulate a second visit after the scheduler cooldown. Reading a
    # current analysis must neither renew nor consume the earlier receipt.
    jobs._last_seen_at.clear()
    await run(charts, warmup)
    assert worker._chart_reads[key][1] is receipt
    await run(
        charts, hint("structure", iid, reason=reason).model_copy(update={"timeframe": period})
    )
    assert len(calls) == expected
    if expected == 2:
        assert key not in worker._chart_reads
    async with db_manager.session() as session:
        bundle = await StructureSnapshotService(MarketRepository(session)).get_bundle(iid, period)
        assert bundle.freshness_state == "fresh" and len(bundle.candles) == 17
        assert bundle.candles[-1].close == Decimal("3722.123456789123456789")


@pytest.mark.asyncio
async def test_matrix_writer_cache_hit_cannot_certify_unpublished_stock_inputs(
    precompute_db, charts, monkeypatch
):
    await ensure_us_stock_references(db_manager)
    iid = "xamd-usdt"
    calls = []
    reads = []

    async def provider(self, path, params):
        calls.append(params)
        return {"data": raw_rows("1d", 30) if "after" not in params else []}

    async def read(*args):
        from types import SimpleNamespace

        reads.append(args[1])
        state = "fresh" if len(reads) == 2 else "missing"
        return SimpleNamespace(cache_state=state, freshness_state=state)

    monkeypatch.setattr(OKXResearchClient, "_get", provider)
    monkeypatch.setattr(AnalysisBundleService, "get_bundle", read)
    await run(
        charts,
        hint("analysis", iid, reason="analysis_matrix_idle_warmup").model_copy(
            update={"visible": False}
        ),
    )
    assert len(calls) == 2 and reads == [iid, iid]
    assert (iid, "1d") not in charts[1]._chart_reads
