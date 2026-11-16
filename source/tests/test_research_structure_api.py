"""Real REST route, source queue and complete structures on isolated storage."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from test_research_envelope import envelope_history
from test_research_publication import Client
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.repositories.research_repository import ResearchRepository
from app.services import research_structure_workbench as structure_module


def current_envelope():
    history = envelope_history()
    now = datetime.now(timezone.utc)
    duration = history.series.duration_ms
    last_close = (int(now.timestamp() * 1000) // duration) * duration
    offset = last_close - duration - history.candles[-1].ts_open
    return history.model_copy(
        update={
            "candles": tuple(
                bar.model_copy(update={"ts_open": bar.ts_open + offset}) for bar in history.candles
            ),
            "received_at": now,
        }
    )


async def seed(workbench, history):
    await workbench.publications.refresh(
        history.series, client=Client(workbench.publications, history)
    )
    return (await workbench.publications.read(history.series))[0]


async def test_cold_structure_read_is_tracked_deduped_then_compact_ready_and_read_only(
    api, monkeypatch
):
    client, market, app = api
    market.allow_external_reads = False
    history = current_envelope()
    source = await seed(market, history)
    service = market.structures
    started, release = asyncio.Event(), asyncio.Event()
    original = service.publications._prepare

    async def held(series):
        started.set()
        await release.wait()
        return await original(series)

    monkeypatch.setattr(service.publications, "_prepare", held)
    path = "/api/v1/research/structure/BTC?product=SPOT&timeframe=4h"
    first = await client.get(path)
    assert first.status_code == 200
    a = first.json()
    assert a["status"] == "building" and a["snapshot"] is None
    await asyncio.wait_for(started.wait(), 2)
    b = (await client.get(path)).json()
    assert a["refresh"]["job_id"] == b["refresh"]["job_id"] and len(market.jobs._jobs) == 1
    release.set()
    done = await market.jobs.wait(a["refresh"]["job_id"], timeout_seconds=10)
    assert done.status == "success" and done.result_snapshot_id.startswith("research-swing:")
    assert done.phase == "completed" and done.progress == 100
    result = (await client.get(path)).json()
    assert result["status"] == "ready" and result["refresh"] is None
    assert result["snapshot"]["price_snapshot_id"] == source.snapshot_id
    assert result["snapshot"]["structure"]["models"]
    assert result["snapshot"]["published_at"] >= result["snapshot"]["reconstructed_at"]

    def forbidden(*args, **kwargs):
        pytest.fail("GET opened archives or built evidence")

    monkeypatch.setattr(market.publications.documents, "get", forbidden)
    monkeypatch.setattr(service.publications, "_prepare", forbidden)
    assert (await client.get(path)).json() == result
    assert not market.jobs._tasks
    schema = app.openapi()
    assert "/api/v1/research/structure/{asset}" in schema["paths"]
    assert "ResearchStructureView" in schema["components"]["schemas"]


async def test_no_source_and_external_disabled_reports_failure_without_fake_market_result_or_spin(
    api,
):
    client, market, _ = api
    market.allow_external_reads = False
    path = "/api/v1/research/structure/BTC?product=SPOT&timeframe=4h"
    first = (await client.get(path)).json()
    assert first["snapshot"] is None and first["refresh"]["scope"] == "research_structure"
    failed = await market.jobs.wait(first["refresh"]["job_id"], timeout_seconds=5)
    assert failed.status == "failed"
    second = (await client.get(path)).json()
    assert second["snapshot"] is None and second["status"] == "source_unavailable"
    assert second["refresh"] is None and len(market.jobs._jobs) == 1
    assert not market.jobs._tasks


async def test_stale_published_price_can_build_truthful_lkg_without_fetching_disabled_sources(
    api, monkeypatch
):
    client, market, _ = api
    market.allow_external_reads = False
    history = envelope_history()
    await seed(market, history)

    async def forbidden(*args, **kwargs):
        pytest.fail("disabled live source was requested")

    monkeypatch.setattr(market.publications, "refresh", forbidden)
    path = "/api/v1/research/structure/BTC?product=SPOT&timeframe=4h"
    first = (await client.get(path)).json()
    assert first["status"] == "building"
    assert (
        await market.jobs.wait(first["refresh"]["job_id"], timeout_seconds=10)
    ).status == "success"
    second = (await client.get(path)).json()
    assert second["status"] == "stale" and second["snapshot"]["structure"]
    assert (
        second["snapshot"]["event_time_ms"]
        == history.candles[-1].ts_open + history.series.duration_ms
    )
    assert second["refresh"] is None and len(market.jobs._jobs) == 1


async def test_recent_successful_source_check_with_old_candles_does_not_create_a_refresh_loop(
    api, monkeypatch
):
    client, market, _ = api
    history = envelope_history()
    await seed(market, history)
    await market.structures.publications.refresh(history.series)

    async def forbidden(*args, **kwargs):
        pytest.fail("a recent successful check must not be retried immediately")

    monkeypatch.setattr(market.publications, "refresh", forbidden)
    path = "/api/v1/research/structure/BTC?product=SPOT&timeframe=4h"
    for _ in range(3):
        view = (await client.get(path)).json()
        assert view["status"] == "stale" and view["snapshot"]["structure"]
        assert view["refresh"] is None
    assert not market.jobs._tasks and not market.jobs._jobs


async def test_recent_source_failure_does_not_block_building_complete_cached_scope(
    api, monkeypatch
):
    client, market, _ = api
    history = envelope_history()
    await seed(market, history)
    at = datetime.now(timezone.utc)
    async with market.publications.database.writer_session() as session:
        await ResearchRepository(session).append_source_attempt(
            history.series.key,
            {
                "status": "source_unavailable",
                "checked_at": at.isoformat(),
                "error_code": "okx_timeout",
                "fact_count": None,
            },
            at=at,
        )

    async def forbidden(*args, **kwargs):
        pytest.fail("a recent source failure is still in its source retry backoff")

    monkeypatch.setattr(market.publications, "refresh", forbidden)
    path = "/api/v1/research/structure/BTC?product=SPOT&timeframe=4h"
    first = (await client.get(path)).json()
    assert first["snapshot"] is None and first["refresh"]
    assert (
        await market.jobs.wait(first["refresh"]["job_id"], timeout_seconds=10)
    ).status == "success"
    second = (await client.get(path)).json()
    assert second["snapshot"]["structure"] and second["status"] == "stale"
    assert second["source_error_code"] == "okx_timeout" and second["refresh"] is None


async def test_price_pin_never_receives_another_window_and_other_product_is_not_substituted(
    api, monkeypatch
):
    client, market, _ = api
    market.allow_external_reads = False
    history = current_envelope()
    old_price = await seed(market, history)
    service = market.structures
    old = await service.publications.refresh(history.series)
    bars = list(history.candles)
    bars[45] = bars[45].model_copy(update={"high": bars[45].high + Decimal("0.1")})
    new_price = await seed(market, history.model_copy(update={"candles": tuple(bars)}))
    started, release = asyncio.Event(), asyncio.Event()
    original = service.publications._prepare

    async def held(series):
        started.set()
        await release.wait()
        return await original(series)

    monkeypatch.setattr(service.publications, "_prepare", held)
    path = "/api/v1/research/structure/BTC?product=SPOT&timeframe=4h"
    first = (await client.get(path)).json()
    assert (
        first["status"] == "stale_revalidating"
        and first["snapshot"]["snapshot_id"] == old.publication.snapshot_id
    )
    pinned = (await client.get(path + "&price_snapshot_id=" + new_price.snapshot_id)).json()
    assert pinned["snapshot"] is None and pinned["refresh"]["job_id"] == first["refresh"]["job_id"]
    assert (
        await client.get(path + "&price_snapshot_id=" + old_price.snapshot_id)
    ).status_code == 409
    assert len(market.jobs._jobs) == 1
    release.set()
    assert (
        await market.jobs.wait(first["refresh"]["job_id"], timeout_seconds=10)
    ).status == "success"
    ready = (await client.get(path + "&price_snapshot_id=" + new_price.snapshot_id)).json()
    assert (
        ready["status"] == "ready"
        and ready["snapshot"]["price_snapshot_id"] == new_price.snapshot_id
    )
    other = (await client.get(path.replace("SPOT", "SWAP"))).json()
    assert other["series"]["product"] == "SWAP" and other["snapshot"] is None
    assert (
        await market.jobs.wait(other["refresh"]["job_id"], timeout_seconds=5)
    ).status == "failed"


async def test_structure_job_waits_for_the_existing_source_job_and_publishes_once(api, monkeypatch):
    client, market, _ = api
    history = current_envelope()
    started, release = asyncio.Event(), asyncio.Event()
    original = market.publications.refresh
    calls = []

    async def provider(series, **kwargs):
        calls.append(series.key)
        started.set()
        await release.wait()
        return await original(series, client=Client(market.publications, history), **kwargs)

    monkeypatch.setattr(market.publications, "refresh", provider)
    source_job = market.refresh(history.series)
    await asyncio.wait_for(started.wait(), 2)
    response = (await client.get("/api/v1/research/structure/BTC?product=SPOT&timeframe=4h")).json()
    await asyncio.sleep(0)
    assert len(market.jobs._jobs) == 2 and calls == [history.series.key]
    release.set()
    receipt = await market.jobs.wait(response["refresh"]["job_id"], timeout_seconds=10)
    assert receipt.status == "success"
    assert market.jobs.status(source_job.job_id).status == "success"
    assert len(calls) == 1
    assert (await client.get("/api/v1/research/structure/BTC?product=SPOT&timeframe=4h")).json()[
        "status"
    ] == "ready"


async def test_cancelled_dependency_pipeline_reaps_both_tasks_and_does_not_immediately_restart(
    api, monkeypatch
):
    client, market, _ = api
    blocked = asyncio.Event()

    async def provider(*args, **kwargs):
        await blocked.wait()

    monkeypatch.setattr(market.publications, "refresh", provider)
    first = (await client.get("/api/v1/research/structure/BTC?product=SPOT&timeframe=4h")).json()
    for _ in range(50):
        if len(market.jobs._tasks) == 2:
            break
        await asyncio.sleep(0.01)
    assert len(market.jobs._tasks) == 2
    await market.jobs.shutdown()
    assert not market.jobs._tasks
    assert market.jobs.status(first["refresh"]["job_id"]).status == "failed"
    after = (await client.get("/api/v1/research/structure/BTC?product=SPOT&timeframe=4h")).json()
    assert after["refresh"] is None and after["snapshot"] is None


async def test_global_structure_deadline_cancels_before_publication_and_keeps_bounded_retry(
    api, monkeypatch
):
    client, market, _ = api
    market.allow_external_reads = False
    history = current_envelope()
    await seed(market, history)
    blocked = asyncio.Event()

    async def delayed(*args, **kwargs):
        await blocked.wait()
        pytest.fail("expired preparation resumed")

    monkeypatch.setattr(market.structures.publications, "_prepare", delayed)
    monkeypatch.setattr(structure_module, "STRUCTURE_REFRESH_TIMEOUT_SECONDS", 0.02)
    path = "/api/v1/research/structure/BTC?product=SPOT&timeframe=4h"
    first = (await client.get(path)).json()
    receipt = await market.jobs.wait(first["refresh"]["job_id"], timeout_seconds=2)
    assert receipt.status == "failed" and receipt.error == "structure_refresh_deadline"
    assert (await market.structures.publications.read(history.series)).publication is None
    later = (await client.get(path)).json()
    assert later["refresh"] is None and not market.jobs._tasks


async def test_new_published_source_is_not_held_back_by_the_previous_inputs_failed_job(
    api, monkeypatch
):
    client, market, _ = api
    market.allow_external_reads = False
    history = current_envelope()
    old = await seed(market, history)
    store = market.structures.publications.structures
    original = store.put

    def failed(*args, **kwargs):
        raise ValueError("test_admission_failure")

    monkeypatch.setattr(store, "put", failed)
    path = "/api/v1/research/structure/BTC?product=SPOT&timeframe=4h"
    first = (await client.get(path)).json()
    assert (
        await market.jobs.wait(first["refresh"]["job_id"], timeout_seconds=10)
    ).status == "failed"
    monkeypatch.setattr(store, "put", original)
    bars = list(history.candles)
    bars[45] = bars[45].model_copy(update={"volume": bars[45].volume + 1})
    new = await seed(market, history.model_copy(update={"candles": tuple(bars)}))
    assert new.snapshot_id != old.snapshot_id
    second = (await client.get(path)).json()
    assert second["refresh"] and second["refresh"]["job_id"] != first["refresh"]["job_id"]
    assert second["source_error_code"] is None
    assert (
        await market.jobs.wait(second["refresh"]["job_id"], timeout_seconds=10)
    ).status == "success"
    ready = (await client.get(path)).json()
    assert ready["status"] == "ready" and ready["snapshot"]["price_snapshot_id"] == new.snapshot_id


@pytest.mark.parametrize(
    "query", ["", "?product=SPOT", "?product=SWAP&timeframe=1h", "?product=FUTURES&timeframe=4h"]
)
async def test_product_and_timeframe_are_explicit_and_validated(api, query):
    client, market, _ = api
    assert (await client.get("/api/v1/research/structure/BTC" + query)).status_code == 422
    assert not market.jobs._tasks
