"""Unattended exact native facts, bounded scheduling and immutable snapshot separation."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.services.btc_derivatives.archive import NATIVE_OI_SAMPLE_TYPE, DerivativesArchive
from app.services.btc_derivatives.contract_oi_archive import read_native_oi_history
from app.services.btc_derivatives.contract_oi_history import native_point, pair_contract_oi
from app.services.btc_derivatives.native_oi_inputs import NATIVE_OI_ENDPOINTS, collect_native_oi
from app.services.btc_derivatives.native_oi_sampling import NativeOiSampler
from app.services.btc_derivatives.sources.adapters import PublicProviderAdapter
from app.services.btc_derivatives.sources.backoff import SourceBackoff
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY
from app.services.refresh_jobs import RefreshJobService
from app.workers.research_public import PublicResearchWorker, research_public_worker

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    for key in (
        "btc_derivatives_live_enabled",
        "research_external_reads_enabled",
        "research_public_worker_enabled",
    ):
        monkeypatch.setattr(settings, key, True)


def wire(provider, name, clock, quantity="100"):
    stamp = str(int(clock.timestamp() * 1000))
    if provider == "bybit":
        return {
            "retCode": 0,
            "time": int(stamp),
            "result": {
                "category": "linear",
                "list": [{"symbol": "BTCUSDT", "singleOpenInterest": quantity, "markPrice": "100"}],
            },
        }
    if provider == "binance_futures":
        return {"symbol": "BTCUSDT", "openInterest": quantity, "time": int(stamp)}
    if provider == "deribit":
        return {
            "result": [
                {
                    "instrument_name": "BTC-PERPETUAL",
                    "base_currency": "BTC",
                    "quote_currency": "USD",
                    "open_interest": quantity,
                    "mark_price": "100",
                    "creation_timestamp": int(stamp),
                }
            ]
        }
    if provider == "okx":
        instrument = "BTC-USDT-SWAP" if name == "open_interest" else "BTC-USD-SWAP"
        return {
            "code": "0",
            "data": [{"instId": instrument, "oi": quantity, "oiUsd": "10000", "ts": stamp}],
        }
    if provider == "bitget":
        if name == "ticker":
            return {
                "code": "00000",
                "data": [
                    {
                        "symbol": "BTCUSDT",
                        "holdingAmount": quantity,
                        "markPrice": "100",
                        "ts": stamp,
                    }
                ],
            }
        return {
            "code": "00000",
            "data": {"openInterestList": [{"symbol": "BTCUSDT", "size": quantity}], "ts": stamp},
        }
    return [{"universe": [{"name": "BTC"}]}, [{"openInterest": quantity, "markPx": "100"}]]


def pipeline(tmp_path, *, only=None):
    clock = [NOW]
    cache = LiveSourceCache(tmp_path / "cache")
    guard = SourceBackoff(clock=lambda: clock[0])
    http = SourceHttpClient(backoff=guard)
    collector = LiveCollector(cache=cache, http=http)
    calls = []
    state = {"quantity": "100", "failed": set(), "gate": None}
    for provider, adapter in collector.adapters.items():
        if only and provider not in only:
            guard.defer(provider, None, reason="verification_disabled", seconds=172800)

        async def fetch(endpoint, *, force, provider=provider):
            calls.append((provider, endpoint.name, force))
            if state["gate"]:
                await state["gate"].wait()
            if provider in state["failed"]:
                return None, None, "verification_source_unavailable", None
            return wire(provider, endpoint.name, clock[0], state["quantity"]), 1, None, clock[0]

        adapter._fetch = fetch
    sampler = NativeOiSampler(
        collector, state_path=tmp_path / "control" / "sampling.json", clock=lambda: clock[0]
    )
    return sampler, collector, clock, state, calls


@pytest.mark.asyncio
async def test_default_sampling_fetches_only_native_inputs_and_preserves_full_snapshot(tmp_path):
    sampler, collector, _, _, calls = pipeline(tmp_path)
    snapshot = {"snapshot_state": "live", "options": [{"preserved": True}], "funding": "preserved"}
    collector.cache._write(collector.cache.snapshot_path, snapshot)
    before = collector.cache.snapshot_path.read_bytes()
    result = await sampler.sync()
    assert result["rows"] == 7 and result["status"] == "ready"
    assert set((provider, name) for provider, name, _ in calls) == {
        (provider, name)
        for provider, names in NATIVE_OI_ENDPOINTS.items()
        for name in (names[:1] if provider == "bitget" else names)
    }
    assert all(force is False for _, _, force in calls)
    assert collector.cache.snapshot_path.read_bytes() == before
    assert not collector.cache.health_path.exists()
    records = collector.archive.read_records(data_type=NATIVE_OI_SAMPLE_TYPE)
    assert len(records) == 7 and all(r["oi_comparison"] is None for r in records)
    assert all(isinstance(r["native_open_interest"], str) for r in records)
    assert not [
        p for p in collector.archive.list_partitions() if p["data_type"].startswith("option")
    ]


@pytest.mark.asyncio
async def test_active_job_dedupe_and_cadence_survive_sampler_restart(tmp_path):
    sampler, collector, clock, state, calls = pipeline(tmp_path, only={"bybit"})
    state["gate"] = asyncio.Event()
    jobs = RefreshJobService()
    first = await sampler.refresh_if_due(jobs)
    repeated = await sampler.refresh_if_due(jobs)
    other = NativeOiSampler(collector, state_path=sampler.state_path, clock=lambda: clock[0])
    joined = await other.refresh_if_due(jobs)
    assert first.job_id == repeated.job_id == joined.job_id
    state["gate"].set()
    assert (await jobs.wait(first.job_id, timeout_seconds=3)).status == "success"
    assert await other.refresh_if_due(jobs) is None and len(calls) == 1
    clock[0] += timedelta(minutes=4)
    assert await other.refresh_if_due(jobs) is None
    clock[0] += timedelta(minutes=1)
    new = await other.refresh_if_due(jobs)
    assert new.job_id != first.job_id
    assert (await jobs.wait(new.job_id, timeout_seconds=3)).status == "success"
    assert len(calls) == 2
    await jobs.shutdown()


@pytest.mark.asyncio
async def test_partial_failure_keeps_other_providers_and_all_failure_is_not_success(tmp_path):
    sampler, collector, clock, state, _ = pipeline(tmp_path, only={"bybit", "okx"})
    state["failed"] = {"okx"}
    result = await sampler.sync()
    assert result["status"] == "partial" and result["rows"] == 1
    assert sampler.status["providers"]["okx"]["status"] == "unavailable"
    old = deepcopy(collector.archive.read_records(data_type=NATIVE_OI_SAMPLE_TYPE))
    clock[0] += timedelta(minutes=5)
    state["failed"].add("bybit")
    jobs = RefreshJobService()
    receipt = await sampler.refresh_if_due(jobs)
    final = await jobs.wait(receipt.job_id, timeout_seconds=3)
    assert final.status == "failed" and "no_verified_observations" in final.error
    assert collector.archive.read_records(data_type=NATIVE_OI_SAMPLE_TYPE) == old
    await jobs.shutdown()


@pytest.mark.asyncio
async def test_one_endpoint_exception_does_not_detach_or_discard_the_other_product(tmp_path):
    sampler, collector, clock, _, _ = pipeline(tmp_path, only={"okx"})

    async def fetch(endpoint, *, force):
        if endpoint.name == "open_interest":
            raise ValueError("raw cache unreadable")
        await asyncio.sleep(0.01)
        return wire("okx", endpoint.name, clock[0]), 1, None, clock[0]

    collector.adapters["okx"]._fetch = fetch
    result = await sampler.sync()
    assert result["rows"] == 1 and result["status"] == "partial"
    rows = collector.archive.read_records(data_type=NATIVE_OI_SAMPLE_TYPE)
    assert len(rows) == 1 and rows[0]["instrument"] == "BTC-USD-SWAP"


@pytest.mark.asyncio
async def test_platform_and_endpoint_guards_skip_scheduling_without_moving_clocks(tmp_path):
    sampler, collector, clock, _, calls = pipeline(tmp_path, only={"bybit"})
    collector.http.backoff.defer("bybit", "linear_tickers", reason="HTTP_503", seconds=600)
    jobs = RefreshJobService()
    assert await sampler.refresh_if_due(jobs) is None
    assert not sampler.state_path.exists() and calls == []
    assert collector.http.state("bybit").last_attempt_at is None
    clock[0] += timedelta(minutes=11)
    receipt = await sampler.refresh_if_due(jobs)
    assert (await jobs.wait(receipt.job_id, timeout_seconds=3)).status == "success"
    await jobs.shutdown()


@pytest.mark.parametrize(
    "key",
    [
        "btc_derivatives_live_enabled",
        "research_external_reads_enabled",
        "research_public_worker_enabled",
    ],
)
@pytest.mark.asyncio
async def test_explicit_disable_does_not_initialize_or_schedule(tmp_path, monkeypatch, key):
    sampler = NativeOiSampler(state_path=tmp_path / "control.json")
    monkeypatch.setattr(settings, key, False)
    jobs = RefreshJobService()
    assert await sampler.refresh_if_due(jobs) is None and sampler.collector is None
    assert not sampler.state_path.exists()
    await jobs.shutdown()


@pytest.mark.asyncio
async def test_two_sampled_days_feed_verified_native_comparison_without_usd_price_effect(tmp_path):
    sampler, collector, clock, state, _ = pipeline(tmp_path, only={"bybit"})
    await sampler.sync()
    clock[0] += timedelta(hours=24)
    state["quantity"] = "125"
    await sampler.sync()
    rows, _ = await collect_native_oi(collector.adapters["bybit"])
    history = read_native_oi_history(collector.archive.root, rows)
    paired = pair_contract_oi(rows, history, as_of=clock[0])
    result = paired[0].oi_comparison
    assert result.change_pct == Decimal("0.25") and result.end_at - result.start_at == timedelta(
        hours=24
    )
    assert result.start_archive_hash in {
        r["content_hash"] for r in collector.archive.list_partitions()
    }
    assert not collector.cache.snapshot_path.exists()


@pytest.mark.parametrize("quantity", ["0", "0.123456789123456789"])
@pytest.mark.asyncio
async def test_zero_and_precise_native_quantity_are_real_observations(tmp_path, quantity):
    sampler, collector, _, state, _ = pipeline(tmp_path, only={"bybit"})
    state["quantity"] = quantity
    assert (await sampler.sync())["rows"] == 1
    raw = collector.archive.read_records(data_type=NATIVE_OI_SAMPLE_TYPE)[0]
    assert raw["native_open_interest"] == quantity


@pytest.mark.asyncio
async def test_bitget_fallback_keeps_same_native_field_contract_as_full_adapter(tmp_path):
    sampler, collector, clock, _, calls = pipeline(tmp_path, only={"bitget"})
    adapter = collector.adapters["bitget"]

    async def fetch(endpoint, *, force):
        calls.append(("bitget", endpoint.name, force))
        body = wire("bitget", endpoint.name, clock[0])
        if endpoint.name == "ticker":
            del body["data"][0]["holdingAmount"]
        return body, 1, None, clock[0]

    adapter._fetch = fetch
    result = await sampler.sync()
    assert result["rows"] == 1 and [n for _, n, _ in calls] == ["ticker", "open_interest"]
    row = collector.archive.read_records(data_type=NATIVE_OI_SAMPLE_TYPE)[0]
    assert (
        row["field_sources"]["native_open_interest"] == "open_interest.data.openInterestList.size"
    )
    assert row["native_open_interest"] == "100"


@pytest.mark.asyncio
async def test_clockless_first_fetch_and_cached_replay_share_one_original_receipt(tmp_path):
    cache = LiveSourceCache(tmp_path / "cache")
    http = SimpleNamespace(
        request=AsyncMock(return_value=(wire("hyperliquid", "meta_and_contexts", NOW), 1, 200))
    )
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY["hyperliquid"], http, cache)
    first, _ = await collect_native_oi(adapter)
    second, _ = await collect_native_oi(adapter)
    assert native_point(first[0]).clock == native_point(second[0]).clock
    assert first[0].collected_at == second[0].collected_at
    assert http.request.await_count == 1


@pytest.mark.asyncio
async def test_timeout_and_application_shutdown_drain_sampling_children(tmp_path):
    sampler, _, _, state, _ = pipeline(tmp_path, only={"bybit"})
    state["gate"] = asyncio.Event()
    sampler.timeout_seconds = 0.02
    with pytest.raises(RuntimeError, match="no_verified_observations"):
        await sampler.sync()
    assert sampler.status["providers"]["bybit"]["status"] == "unavailable"
    sampler.state_path.unlink()
    sampler.timeout_seconds = 45
    jobs = RefreshJobService()
    receipt = await sampler.refresh_if_due(jobs)
    await asyncio.sleep(0.01)
    await jobs.shutdown()
    assert jobs.status(receipt.job_id).status == "failed" and not jobs._tasks
    assert sampler.status["providers"]["bybit"]["status"] == "cancelled"


def test_parallel_archive_writers_share_full_file_and_index_transaction(tmp_path):
    a, b = DerivativesArchive(tmp_path), DerivativesArchive(tmp_path)
    data = [
        {
            "provider": "bybit",
            "instrument": "BTCUSDT",
            "native_open_interest": "0.123456789123456789",
        }
    ]

    def append(index):
        target = a if index % 2 else b
        return target.append(
            provider="bybit",
            underlying="BTC",
            data_type=NATIVE_OI_SAMPLE_TYPE,
            captured_at=NOW,
            records=data,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(append, range(24)))
    assert sum(r.created for r in results) == 1
    assert (
        len(a.list_partitions()) == 1 and len(a.read_records(data_type=NATIVE_OI_SAMPLE_TYPE)) == 1
    )
    assert not list(tmp_path.rglob("*.tmp"))


def test_archive_identity_and_deletion_cannot_escape_its_root(tmp_path):
    archive = DerivativesArchive(tmp_path / "archive")
    outside = tmp_path / "keep.txt"
    outside.write_text("keep", "utf-8")
    with pytest.raises(ValueError, match="identity_invalid"):
        archive.append(
            provider="../elsewhere",
            underlying="BTC",
            data_type=NATIVE_OI_SAMPLE_TYPE,
            captured_at=NOW,
            records=[],
        )
    with pytest.raises(ValueError, match="path_invalid"):
        archive._delete("fake", "../keep.txt")
    assert outside.read_text("utf-8") == "keep"


@pytest.mark.asyncio
async def test_cancellation_joins_short_archive_publication_before_job_finishes(
    tmp_path, monkeypatch
):
    sampler, collector, _, _, _ = pipeline(tmp_path, only={"bybit"})
    entered, release = Event(), Event()
    original = collector.archive.append

    def held(**kwargs):
        entered.set()
        assert release.wait(2)
        return original(**kwargs)

    monkeypatch.setattr(collector.archive, "append", held)
    task = asyncio.create_task(sampler.sync())
    assert await asyncio.to_thread(entered.wait, 2)
    task.cancel()
    await asyncio.sleep(0.01)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(collector.archive.list_partitions()) == 1
    assert sampler.status["providers"]["bybit"]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_corrupt_sampling_control_does_not_silently_reset_cadence(tmp_path):
    sampler, _, _, _, calls = pipeline(tmp_path)
    sampler.state_path.parent.mkdir()
    sampler.state_path.write_text("broken", "utf-8")
    jobs = RefreshJobService()
    with pytest.raises(ValueError):
        await sampler.refresh_if_due(jobs)
    assert calls == [] and sampler.state_path.read_text("utf-8") == "broken"
    assert "error" in sampler.status
    await jobs.shutdown()


@pytest.mark.asyncio
async def test_worker_default_enables_sampling_and_core_failure_cannot_starve_it(monkeypatch):
    assert research_public_worker.collect_native_oi
    native = SimpleNamespace(
        refresh_if_due=AsyncMock(return_value=SimpleNamespace(job_id="native")),
        status={"enabled": True},
    )
    worker = PublicResearchWorker(native_oi_service=native, collect_native_oi=True)
    worker._run_sources = AsyncMock(side_effect=RuntimeError("other source database unavailable"))
    with pytest.raises(RuntimeError, match="other source"):
        await worker.run_once()
    native.refresh_if_due.assert_awaited_once()
    worker._run_sources = AsyncMock(side_effect=asyncio.CancelledError())
    native.refresh_if_due.reset_mock()
    with pytest.raises(asyncio.CancelledError):
        await worker.run_once()
    native.refresh_if_due.assert_not_awaited()
