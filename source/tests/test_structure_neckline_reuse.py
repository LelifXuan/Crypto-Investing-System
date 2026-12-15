"""Neckline-history parent refresh reuses its fresh published candles."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_precompute import precompute_db as precompute_db
from test_precompute_chart_priority import jobs as jobs

from app.schemas.market import CandleRead, PrecomputeHintRequest
from app.services import cache_registry
from app.services.structure import StructureSnapshotService, snapshot_service
from app.workers import precompute_worker as worker_module

BASE = datetime(2026, 1, 1, tzinfo=UTC)
STEM = [70, 72, 74, 78, 83, 93, 110, 103, 96, 92, 88, 85, 89, 93]
LOWER = [91, 90, 84, 93, 94, 80, 91, 90, 82, 92, 93]
FIXED_NOW = datetime(2026, 6, 1, 12, 5, tzinfo=UTC)


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED_NOW if tz is None else FIXED_NOW.astimezone(tz)


def _rows(values, *, start=BASE, hours=4):
    rows = []
    for i, value in enumerate(values):
        price = Decimal(value)
        low = Decimal(80) if hours == 4 and i == 11 else price
        high = price
        rows.append(
            CandleRead(
                candle_id=i,
                instrument_id="BTC",
                source="fixture",
                timeframe=f"{hours}h",
                ts_open=start + timedelta(hours=i * hours),
                open=price,
                high=high,
                low=low,
                close=price,
                volume=i + 1,
            )
        )
    return rows


def _parent_rows(*, shift_hours=0):
    rows = _rows(STEM + [100, 98, 92, 80, 72])
    last_open = datetime(2026, 6, 1, 8, 0, tzinfo=UTC) - timedelta(hours=shift_hours)
    start = last_open - timedelta(hours=4 * (len(rows) - 1))
    for i, row in enumerate(rows):
        row.ts_open = start + timedelta(hours=4 * i)
    return rows


def _fake_repo(parent_rows, lower_rows):
    store = {}
    upserts = []

    async def get_cache(key):
        return store.get(key)

    async def upsert(**kwargs):
        upserts.append(kwargs)
        cache = SimpleNamespace(
            payload_json=kwargs["payload_json"],
            cache_state=kwargs.get("cache_state") or kwargs["status"],
            status=kwargs["status"],
            expires_at=kwargs.get("expires_at"),
            snapshot_at=kwargs.get("snapshot_at"),
        )
        store[kwargs["cache_key"]] = cache
        return cache

    async def list_candles(instrument_id, timeframe, limit=200, **kwargs):
        assert instrument_id == "BTC"
        return list(lower_rows) if timeframe == "1h" else list(parent_rows)

    return (
        SimpleNamespace(
            get_page_snapshot_cache=get_cache,
            upsert_page_snapshot_cache=upsert,
            list_candles=list_candles,
        ),
        store,
        upserts,
    )


@pytest.mark.asyncio
async def test_republish_reuses_fresh_published_parent_and_refines_band(monkeypatch):
    monkeypatch.setattr(snapshot_service, "datetime", FixedDateTime)
    monkeypatch.setattr(cache_registry, "datetime", FixedDateTime)
    parent = _parent_rows()
    lower = _rows([100] * 11 + LOWER + [90] * 6, start=parent[7].ts_open, hours=1)
    repo, store, upserts = _fake_repo(parent, lower)
    service = StructureSnapshotService(repo)
    initial = service._build_bundle_from_candles(
        "BTC", "4h", parent, include_geometry=True, cache_state="fresh"
    )
    assert "refinement" not in initial.snapshot.classic_patterns["reversal_observations"][0]
    await service._persist_bundle("BTC", "4h", initial, include_geometry=True, candles_limit=220)
    before_upserts = len(upserts)

    reused = await service.persist_bundle_from_published(
        "BTC", "4h", include_geometry=True, candles_limit=220
    )

    assert reused is not None
    observation = reused.snapshot.classic_patterns["reversal_observations"][0]
    assert observation["refinement"]["status"] == "refined"
    assert observation["refinement"]["timeframe"] == "1h"
    assert (
        observation["anchors"]
        == initial.snapshot.classic_patterns["reversal_observations"][0]["anchors"]
    )
    assert (
        observation["neckline_band"]
        == initial.snapshot.classic_patterns["reversal_observations"][0]["neckline_band"]
    )
    assert reused.snapshot.snapshot_version != initial.snapshot.snapshot_version
    assert reused.candles == initial.candles
    assert len(upserts) > before_upserts
    refreshed = next(
        cache.payload_json["snapshot"]["classic_patterns"]["reversal_observations"][0].get(
            "refinement"
        )
        for cache in store.values()
        if cache.payload_json["snapshot"]["snapshot_version"] == reused.snapshot.snapshot_version
    )
    assert refreshed["status"] == "refined"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "stale", "stale_freshness"])
async def test_republish_requires_fresh_published_parent(case, monkeypatch):
    monkeypatch.setattr(snapshot_service, "datetime", FixedDateTime)
    monkeypatch.setattr(cache_registry, "datetime", FixedDateTime)
    parent = _parent_rows(shift_hours=8 if case == "stale_freshness" else 0)
    repo, store, upserts = _fake_repo(parent, [])
    service = StructureSnapshotService(repo)
    if case != "missing":
        initial = service._build_bundle_from_candles(
            "BTC", "4h", parent, include_geometry=True, cache_state="fresh"
        )
        await service._persist_bundle(
            "BTC", "4h", initial, include_geometry=True, candles_limit=220
        )
        if case == "stale":
            for cache in store.values():
                cache.expires_at = FIXED_NOW - timedelta(seconds=1)
    before = len(upserts)
    result = await service.persist_bundle_from_published(
        "BTC", "4h", include_geometry=True, candles_limit=220
    )
    assert result is None
    assert len(upserts) == before


@pytest.mark.asyncio
async def test_neckline_history_worker_reuses_parent_without_provider(
    precompute_db, jobs, monkeypatch
):
    worker = worker_module.PrecomputeWorker()
    seen = []

    async def reuse(self, instrument_id, timeframe, **kwargs):
        seen.append((instrument_id, timeframe, kwargs))
        return SimpleNamespace(snapshot=SimpleNamespace(snapshot_version="reused"))

    async def prepare(*_args, **_kwargs):
        raise AssertionError("provider must not be fetched for a reusable parent")

    monkeypatch.setattr(StructureSnapshotService, "persist_bundle_from_published", reuse)
    monkeypatch.setattr(worker_module, "prepare_candle_refresh", prepare)
    request = PrecomputeHintRequest(
        current_page="market-structure",
        instrument_id="xmu-usdt",
        timeframe="4h",
        reason="neckline_history",
        priority=6,
        candidates=["structure"],
        visible=True,
    )
    key = (await jobs.enqueue_hint(request)).queued_keys[0]
    assert await jobs.process_next(None, run_task=worker._run_task)
    assert (await jobs.task_status(key)).status == "completed"
    assert seen == [
        (
            "xmu-usdt",
            "4h",
            {"include_geometry": True, "candles_limit": 220},
        )
    ]


@pytest.mark.asyncio
async def test_neckline_history_worker_falls_back_when_parent_not_reusable(
    precompute_db, jobs, monkeypatch
):
    worker = worker_module.PrecomputeWorker()
    worker._remember_chart_read = lambda *_args: None  # noqa: SLF001
    calls = []

    async def reuse(self, instrument_id, timeframe, **kwargs):
        return None

    async def prepare(repository, instrument_id, timeframe, limit):
        calls.append(("prepare", instrument_id, timeframe, limit))
        return "prepared"

    async def execute(repository, task, **kwargs):
        calls.append(("execute", task.reason, kwargs.get("structure_inputs")))

    monkeypatch.setattr(StructureSnapshotService, "persist_bundle_from_published", reuse)
    monkeypatch.setattr(worker_module, "prepare_candle_refresh", prepare)
    monkeypatch.setattr(jobs, "_execute_task", execute)
    request = PrecomputeHintRequest(
        current_page="market-structure",
        instrument_id="xmu-usdt",
        timeframe="4h",
        reason="neckline_history",
        priority=6,
        candidates=["structure"],
        visible=True,
    )
    key = (await jobs.enqueue_hint(request)).queued_keys[0]
    assert await jobs.process_next(None, run_task=worker._run_task)
    assert (await jobs.task_status(key)).status == "completed"
    assert calls == [
        ("prepare", "xmu-usdt", "4h", 221),
        ("execute", "neckline_history", "prepared"),
    ]
