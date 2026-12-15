"""A partial matrix must start real, deduped work instead of waiting forever."""

import asyncio

import pytest

from app.services.refresh_jobs import RefreshJobService
from app.services.strategy_unified import scan_refresh

ASSETS = ("btc", "eth", "hype", "okb")


def partial_scan():
    return {
        "instruments": [f"{asset}-usdt-perp" for asset in ASSETS],
        "matrix": [
            {
                "instrument_id": f"{asset}-usdt-perp",
                "timeframe": tf,
                "cache_state": "fresh" if asset == "btc" else "missing",
            }
            for asset in ASSETS
            for tf in ("1w", "1d", "4h")
        ],
        "cache_meta": {},
    }


@pytest.fixture
def jobs(monkeypatch):
    service = RefreshJobService()
    monkeypatch.setattr(scan_refresh, "refresh_job_service", service)
    monkeypatch.setattr(scan_refresh, "_attempts", {})
    return service


@pytest.mark.asyncio
async def test_missing_assets_build_once_serially_and_publish_incrementally(monkeypatch, jobs):
    calls = []
    active = 0
    maximum = 0

    async def build(instrument):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        calls.append(instrument)
        active -= 1
        return {}

    def enqueue(instrument, *, reason):
        assert reason == "scan_missing_input"
        return jobs.enqueue(
            scope="strategy_unified", dedupe_key=instrument, operation=lambda: build(instrument)
        )

    publications = []

    async def publish():
        publications.append(len(calls))

    monkeypatch.setattr(scan_refresh, "enqueue_unified_rebuild", enqueue)
    monkeypatch.setattr(
        "app.workers.precompute_worker.precompute_worker._refresh_scan_cache", publish
    )
    original = partial_scan()
    first = scan_refresh.ensure_scan_refresh(original)
    second = scan_refresh.ensure_scan_refresh(original, force=True)
    receipt = first["cache_meta"]["refresh_job"]
    assert second["cache_meta"]["refresh_job"]["job_id"] == receipt["job_id"]
    assert "refresh_job" not in original["cache_meta"]
    final = await jobs.wait(receipt["job_id"], timeout_seconds=3)
    assert final.status == "success"
    assert set(calls) == {f"{asset}-usdt-perp" for asset in ASSETS if asset != "btc"}
    assert maximum == 1
    assert publications == [1, 2, 3]
    assert final.progress == 100


@pytest.mark.asyncio
async def test_failure_does_not_starve_other_assets_or_retry_on_each_poll(monkeypatch, jobs):
    calls = []

    async def build(instrument):
        calls.append(instrument)
        if instrument.startswith("eth"):
            raise RuntimeError("source unavailable")
        return {}

    def enqueue(instrument, **kwargs):
        return jobs.enqueue(
            scope="strategy_unified", dedupe_key=instrument, operation=lambda: build(instrument)
        )

    async def publish():
        pass

    monkeypatch.setattr(scan_refresh, "enqueue_unified_rebuild", enqueue)
    monkeypatch.setattr(
        "app.workers.precompute_worker.precompute_worker._refresh_scan_cache", publish
    )
    result = scan_refresh.ensure_scan_refresh(partial_scan())
    job_id = result["cache_meta"]["refresh_job"]["job_id"]
    final = await jobs.wait(job_id, timeout_seconds=3)
    assert final.status == "failed"
    assert len(calls) == 3
    assert "eth-usdt-perp" in final.error
    again = scan_refresh.ensure_scan_refresh(partial_scan())
    assert again["cache_meta"]["refresh_job"]["job_id"] == job_id
    assert len(calls) == 3
    retried = scan_refresh.ensure_scan_refresh(partial_scan(), force=True)
    assert retried["cache_meta"]["refresh_job"]["job_id"] != job_id
    await jobs.shutdown()


def test_complete_matrix_does_not_enqueue(jobs):
    data = partial_scan()
    for cell in data["matrix"]:
        cell["cache_state"] = "fresh"
    assert scan_refresh.ensure_scan_refresh(data) is data
    assert not jobs._jobs


async def test_complete_repaired_inputs_do_not_inherit_a_previous_failed_attempt(monkeypatch, jobs):
    async def fail(instruments, job_id):
        raise RuntimeError("transient failure")

    monkeypatch.setattr(scan_refresh, "_refresh", fail)
    data = partial_scan()
    receipt = scan_refresh.ensure_scan_refresh(data)["cache_meta"]["refresh_job"]
    await jobs.wait(receipt["job_id"], timeout_seconds=1)
    for cell in data["matrix"]:
        cell["cache_state"] = "fresh"
    data["cache_meta"]["refresh_job"] = jobs.status(receipt["job_id"]).model_dump(mode="json")
    repaired = scan_refresh.ensure_scan_refresh(data)
    assert "refresh_job" not in repaired["cache_meta"]
    assert data["cache_meta"]["refresh_job"]["status"] == "failed"
    assert tuple(sorted(data["instruments"])) not in scan_refresh._attempts
    # A later, distinct gap starts a new repair immediately; it must not inherit
    # the completed cycle's failure/cooldown after a fully healthy observation.
    data["matrix"][0]["cache_state"] = "missing"
    next_receipt = scan_refresh.ensure_scan_refresh(data)["cache_meta"]["refresh_job"]
    assert next_receipt["job_id"] != receipt["job_id"]
    await jobs.wait(next_receipt["job_id"], timeout_seconds=1)


@pytest.mark.asyncio
async def test_job_cancellation_is_terminal_and_does_not_requeue_on_poll(monkeypatch, jobs):
    async def wait_forever(instruments, job_id):
        await asyncio.Event().wait()

    monkeypatch.setattr(scan_refresh, "_refresh", wait_forever)
    result = scan_refresh.ensure_scan_refresh(partial_scan())
    job_id = result["cache_meta"]["refresh_job"]["job_id"]
    await jobs.shutdown()
    assert jobs.status(job_id).status == "failed"
    again = scan_refresh.ensure_scan_refresh(partial_scan())
    assert again["cache_meta"]["refresh_job"]["job_id"] == job_id


def test_scan_scope_excludes_retired_assets_from_cached_matrix_and_ranked(jobs):
    import re
    from pathlib import Path

    state = (Path(__file__).parents[1] / "app/static/core/state.js").read_text("utf-8")
    visible = set(re.findall(r'id: "([a-z]+-usdt-perp)"', state))
    assert visible == scan_refresh.SCAN_INSTRUMENT_IDS == {f"{a}-usdt-perp" for a in ASSETS}
    data = partial_scan()
    for cell in data["matrix"]:
        cell["cache_state"] = "fresh"
    data["ranked"] = [{"instrument_id": "bnb-usdt-perp"}]
    for removed in ("xaut-usdt-perp", "bnb-usdt-perp"):
        data["instruments"].append(removed)
        data["matrix"].append({"instrument_id": removed, "cache_state": "missing"})
    filtered = scan_refresh.ensure_scan_refresh(data)
    assert set(filtered["instruments"]) == visible
    assert len(filtered["matrix"]) == 12
    assert filtered["ranked"] == []
    assert not jobs._jobs


def test_cold_scan_enqueues_for_catalog_assets_without_synchronous_build(monkeypatch):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from test_strategy_scan_endpoint_resilience import _app

    calls = []

    def ensure(payload, *, force=False):
        calls.append((payload, force))
        return {**payload, "cache_meta": {"refresh_job": {"job_id": "tracked-cold"}}}

    monkeypatch.setattr("app.api.v1.endpoints.strategy.ensure_scan_refresh", ensure)
    app = _app(
        monkeypatch,
        instruments=[
            SimpleNamespace(instrument_id=f"{asset}-usdt-perp")
            for asset in (*ASSETS, "bnb", "xaut")
        ],
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/scan")
    assert response.status_code == 200
    assert response.json()["cache_meta"]["refresh_job"]["job_id"] == "tracked-cold"
    assert set(calls[0][0]["instruments"]) == scan_refresh.SCAN_INSTRUMENT_IDS
    assert calls[0][1] is False
