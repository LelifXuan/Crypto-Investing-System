"""No chart visit is necessary to publish a replayable US equity receipt."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_equity_flow import parse, raw

from app.core.config import settings
from app.schemas.equity_flow import SourceState
from app.services import equity_flow_reader as reader
from app.services.equity_flow_collection import EquityFlowCollector, collection_windows
from app.services.refresh_jobs import RefreshJobService
from app.workers.research_public import PublicResearchWorker, research_public_worker

FRIDAY = datetime(2026, 12, 11, 23, 6, tzinfo=UTC)


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "research_external_reads_enabled", True)
    monkeypatch.setattr(settings, "research_public_worker_enabled", True)


@pytest.mark.parametrize(
    ("time", "day", "at"),
    [
        ("2026-11-26T22:00:00", "2026-11-25", "21:15"),
        ("2026-11-27T18:14:59", "2026-11-25", "21:15"),
        ("2026-11-27T18:15:00", "2026-11-27", "18:15"),
        ("2026-07-13T20:15:00", "2026-07-13", "20:15"),
        ("2026-12-14T21:14:59", "2026-12-11", "21:15"),
        ("2026-12-14T21:15:00", "2026-12-14", "21:15"),
    ],
)
def test_calendar(time, day, at):
    windows = collection_windows(datetime.fromisoformat(time + "Z"))
    assert windows["prices"] == windows["eastmoney"] == datetime.fromisoformat(day + "T" + at + "Z")


def test_separate_source_cutoffs_and_unknown_calendar():
    before = collection_windows(datetime.fromisoformat("2026-12-14T21:29:59Z"))
    assert before["coinglass"].date() == FRIDAY.date()
    middle = collection_windows(datetime.fromisoformat("2026-12-15T05:30:00+08:00"))
    assert middle["coinglass"].day == 14
    assert middle["short_volume"].day == 11
    after = collection_windows(datetime.fromisoformat("2026-12-14T23:05:00Z"))
    assert after["short_volume"] == after["short_interest"] and after["short_interest"].day == 14
    with pytest.raises(ValueError):
        collection_windows(datetime(2029, 1, 2, tzinfo=UTC))
    with pytest.raises(ValueError):
        collection_windows(FRIDAY.replace(tzinfo=None))


def observed(kind, cutoff, *, archived=True, through=None, status="ready"):
    if kind == "short_interest":
        through = cutoff.date() - timedelta(days=14)
    return SourceState(
        source=kind,
        status=status,
        fetched_at=cutoff,
        through=through or cutoff.date(),
        archived=archived,
        count=1,
    ), []


async def finish(collector, jobs):
    receipt = await collector.refresh_if_due(jobs)
    assert receipt
    final = await jobs.wait(receipt.job_id, timeout_seconds=3)
    return final.status


async def test_worker_lifecycle_independent_failures_and_concurrent_dedup(tmp_path):
    assert research_public_worker.collect_equity and not PublicResearchWorker().collect_equity
    gate = asyncio.Event()
    started = asyncio.Event()
    active = set()
    calls = []

    async def read(kind, symbol, *, collect_after):
        provider = "finra" if kind.startswith("short_") else kind
        assert provider not in active
        active.add(provider)
        assert len(active) <= 3
        if len(active) == 3:
            started.set()
        await gate.wait()
        active.remove(provider)
        calls.append((kind, symbol))
        return observed(kind, collect_after)

    jobs = RefreshJobService()
    collector = EquityFlowCollector(
        clock=lambda: FRIDAY, reader=read, state_path=tmp_path / "state.json"
    )
    worker = PublicResearchWorker(jobs=jobs, collect_equity=True, equity_service=collector)
    worker._run_sources = AsyncMock(side_effect=RuntimeError("macro failure"))
    with pytest.raises(RuntimeError, match="macro failure"):
        await worker.run_once()
    await asyncio.wait_for(started.wait(), 2)
    job = worker.status["equity_flow"]["last_job_id"]
    worker._run_sources = AsyncMock()
    assert (await worker.run_once())[0].job_id == job
    gate.set()
    assert (await jobs.wait(job, timeout_seconds=3)).status == "success"
    assert len(calls) == len(set(calls)) == 28
    assert {s for k, s in calls if k == "prices"} == {"MU", "WDC", "AMD", "NVDA", "ANT"}
    assert {s for k, s in calls if k == "coinglass"} == {
        "MU",
        "WDC",
        "AMD",
        "NVDA",
        "ANT",
        "QQQ",
        "SPY",
        "SOXX",
    }
    assert not await worker.run_once()
    await worker.stop()
    await jobs.shutdown()


async def test_only_failed_sources_retry_with_restart_and_cadence(tmp_path):
    clock = [FRIDAY]
    bad = {"MU": "unarchived", "AMD": "no_response", "NVDA": "lagged", "WDC": "stale"}
    calls = []

    async def read(kind, symbol, *, collect_after):
        calls.append((kind, symbol))
        if kind == "coinglass" and symbol in bad:
            failure = bad[symbol]
            if failure == "no_response":
                raise TimeoutError
            return observed(
                kind,
                collect_after,
                archived=failure != "unarchived",
                through=collect_after.date() - timedelta(days=int(failure == "lagged")),
                status="stale" if failure == "stale" else "ready",
            )
        return observed(kind, collect_after)

    jobs = RefreshJobService()

    def create():
        return EquityFlowCollector(
            clock=lambda: clock[0], reader=read, state_path=tmp_path / "retry.json"
        )

    collector = create()
    assert await finish(collector, jobs) == "success"
    assert collector.status["last_result"] == dict(verified=24, pending=4, skipped=0)
    assert not await collector.refresh_if_due(jobs)
    calls.clear()
    collector = create()
    assert await finish(collector, jobs) == "success"
    assert len(collector.status["pending_sources"]) == 4
    assert len(calls) == 24 and not any(k == "coinglass" and s in bad for k, s in calls)
    calls.clear()
    clock[0] += timedelta(minutes=14)
    assert not await collector.refresh_if_due(jobs)
    del bad["NVDA"]
    clock[0] += timedelta(minutes=1)
    assert await finish(collector, jobs) == "success"
    assert len(calls) == 4 and collector.status["last_result"]["pending"] == 3
    clock[0] += timedelta(hours=1)
    assert await finish(collector, jobs) == "failed"
    clock[0] += timedelta(hours=4)
    assert await finish(collector, jobs) == "failed"
    clock[0] += timedelta(days=1)
    assert not await collector.refresh_if_due(jobs)
    clock[0] = datetime(2026, 12, 14, 21, 31, tzinfo=UTC)
    calls.clear()
    bad.clear()
    assert await finish(collector, jobs) == "success"
    assert len(calls) == 18 and all(not k.startswith("short") for k, _ in calls)
    await jobs.shutdown()


async def test_stop_drains_inflight_and_does_not_start_remaining_sources(tmp_path, monkeypatch):
    gate = asyncio.Event()
    entered = asyncio.Event()
    calls = []

    async def read(kind, symbol, *, collect_after):
        calls.append(kind)
        entered.set()
        await gate.wait()
        return observed(kind, collect_after)

    service = EquityFlowCollector(clock=lambda: FRIDAY, reader=read, state_path=tmp_path / "state")
    jobs = RefreshJobService()
    for flag in ("research_public_worker_enabled", "research_external_reads_enabled"):
        monkeypatch.setattr(settings, flag, False)
        assert not await service.refresh_if_due(jobs)
        monkeypatch.setattr(settings, flag, True)
    receipt = await service.refresh_if_due(jobs)
    await asyncio.wait_for(entered.wait(), 2)
    stop = asyncio.create_task(service.stop(jobs))
    await asyncio.sleep(0)
    assert not stop.done()
    gate.set()
    await stop
    assert jobs.status(receipt.job_id).status == "success"
    assert 0 < len(calls) <= 3 and service.status["last_result"]["skipped"] == 28 - len(calls)
    await jobs.shutdown()


async def test_cross_cutoff_shared_read_cancellation_and_archive_recovery(tmp_path, monkeypatch):
    cutoff = FRIDAY.replace(hour=21, minute=30)
    now = cutoff + timedelta(minutes=2)

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    paths = SimpleNamespace(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")
    monkeypatch.setattr(reader, "app_paths", paths)
    monkeypatch.setattr(reader, "datetime", FixedClock)
    path = paths.cache_dir / "equity-flow-v1" / "MU" / "coinglass.json"
    before = cutoff - timedelta(seconds=1)
    reader._publish(path, "coinglass", "MU", before, parse(raw("2026-12-10")))
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def fetch(symbol):
        assert symbol == "MU"
        entered.set()
        await gate.wait()
        return parse(raw())

    mock = AsyncMock(side_effect=fetch)
    monkeypatch.setitem(reader.READERS, "coinglass", (mock, reader.StockFlowDay))

    async def get(**kwargs):
        return await reader.read_series("coinglass", "MU", **kwargs)

    assert (await get())[0].through.day == 10
    scheduled = asyncio.create_task(get(collect_after=cutoff))
    await asyncio.wait_for(entered.wait(), 2)
    page = asyncio.create_task(get(force=True))
    await asyncio.sleep(0.04)
    scheduled.cancel()
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await scheduled
    assert (await page)[0].through.day == 11
    assert (await get(collect_after=cutoff))[0].archived
    assert (await get(as_of=before))[0].through.day == 10
    path.unlink()
    state, rows = await get(collect_after=cutoff)
    assert state.fetched_at == now and state.archived and len(rows) == 2
    assert mock.await_count == 1
    assert not any(k[1] == path for k in reader._pending)
    with pytest.raises(ValueError):
        await get(collect_after=cutoff, as_of=now)


async def test_corrupt_backoff_does_not_suppress_new_receipts(tmp_path, caplog):
    path = tmp_path / "state"
    path.write_text("invalid")

    async def read(kind, symbol, *, collect_after):
        return observed(kind, collect_after)

    jobs = RefreshJobService()
    service = EquityFlowCollector(clock=lambda: FRIDAY, reader=read, state_path=path)
    assert await finish(service, jobs) == "success"
    assert "equity_collection_retry_state_invalid" in caplog.text
    assert service.status["last_result"]["verified"] == 28
    assert service.status["pending_sources"] == []
    await jobs.shutdown()


async def test_daily_holdings_check_refreshes_overdue_settlement(tmp_path, monkeypatch):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return FRIDAY

    monkeypatch.setattr(reader, "datetime", Fixed)
    paths = SimpleNamespace(cache_dir=tmp_path / "cache", data_dir=tmp_path / "data")
    monkeypatch.setattr(reader, "app_paths", paths)
    path = paths.cache_dir / "equity-flow-v1" / "MU" / "short_interest.json"
    model = reader.READERS["short_interest"][1]
    reader._publish(
        path,
        "short_interest",
        "MU",
        FRIDAY - timedelta(seconds=1),
        [model(day="2026-09-30", short=180)],
    )
    fetch = AsyncMock(return_value=[model(day="2026-11-30", short=170)])
    monkeypatch.setitem(reader.READERS, "short_interest", (fetch, model))
    state, rows = await reader.read_series(
        "short_interest", "MU", collect_after=FRIDAY - timedelta(minutes=1)
    )
    fetch.assert_awaited_once()
    assert rows[0].short == 170
    assert state.through.month == 11
