"""Publication, immutable originals, known-time LKG and closed-window dedupe."""

import asyncio
import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from test_research_eth_withdrawal_client import NOW, client
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_archive_lock import ResearchArchiveError
from app.services.refresh_jobs import RefreshJobService
from app.services.research_archive_inventory import inventory_archive
from app.services.research_eth_withdrawals import SOURCE, ETHWithdrawalService, target_window


@pytest.fixture
async def withdrawals(publisher):
    state = {"at": NOW, "fault": None, "kind": "some", "shift": 0, "sessions": []}

    def factory(*, clock, observer):
        c, network = client(state["fault"], kind=state["kind"], shift=state["shift"])
        c.clock, c.observer = clock, observer
        state["sessions"].append(network)
        return c

    service = ETHWithdrawalService(
        publisher.database, publisher.documents, client_factory=factory, clock=lambda: state["at"]
    )
    yield service, state
    assert all(s.is_closed for network in state["sessions"] for s in network["clients"])


async def read(service, **kwargs):
    return await service.view("ETH", RefreshJobService(), allow_refresh=False, **kwargs)


async def test_complete_publication_raw_replay_and_reference_inventory(
    withdrawals, publisher, tmp_path
):
    service, state = withdrawals
    result = await service.sync()
    assert result["status"] == "ready"
    view = await read(service)
    assert view.status == "ready" and len(view.records) == 1
    record = view.records[0]
    assert str(record.fact.values["total"]) == "6E-9"
    assert record.fact.values["zero_address"] != 0
    proof = await service.verify(view.publication_attempt_id)
    assert (
        proof.matched
        and proof.original_responses > 60
        and proof.referenced_documents < 6
        and not proof.network_used
    )
    inventory = inventory_archive(tmp_path / "publication.db", publisher.documents.root)
    assert (
        not inventory.issues and inventory.unique_referenced_objects == proof.referenced_documents
    )
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
    past = await read(service, as_of=state["at"] - timedelta(seconds=1))
    assert not past.records and past.refresh_job_id is None


async def test_source_failure_preserves_lkg_backoff_and_all_failed_originals(
    withdrawals, publisher, tmp_path
):
    service, state = withdrawals
    await service.sync()
    old = await read(service)
    state.update(at=NOW + timedelta(minutes=1), fault="denied")
    result = await service.sync()
    assert result["status"] == "source_unavailable" and result["error_code"] == "compact_http_403"
    current = await read(service)
    assert current.records == old.records and current.status == "stale"
    jobs = RefreshJobService()
    backoff = await service.view("ETH", jobs)
    assert backoff.refresh_job_id is None and not jobs._tasks
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues


async def test_zero_is_only_from_complete_root_checked_window(withdrawals):
    service, state = withdrawals
    state["kind"] = "empty"
    assert (await service.sync())["status"] == "ready"
    view = await read(service)
    assert (
        view.records[0].fact.values["total"] == 0
        and view.records[0].fact.metadata["block_count"] == 1200
    )
    assert (await service.verify(view.publication_attempt_id)).matched


async def test_bad_latest_pack_falls_back_and_explicit_verify_fails(withdrawals, publisher):
    service, state = withdrawals
    await service.sync()
    old = await read(service)
    state.update(at=NOW + timedelta(minutes=1), kind="many")
    await service.sync()
    latest = await read(service)
    async with publisher.database.session_factory() as session:
        attempt = await session.get(EventStore, latest.publication_attempt_id)
        digest = attempt.payload["archive_document_hashes"][0]
    publisher.documents._path(digest).write_bytes(b"corrupt gzip")
    assert (await read(service)).records == old.records
    with pytest.raises(ValueError):
        await service.verify(latest.publication_attempt_id)


async def test_a_b_a_revision_keeps_original_first_known(withdrawals):
    service, state = withdrawals
    await service.sync()
    original = (await read(service)).records
    state.update(at=NOW + timedelta(minutes=1), kind="many")
    await service.sync()
    assert (await read(service)).records != original
    state.update(at=NOW + timedelta(minutes=2), kind="some")
    await service.sync()
    assert (await read(service)).records == original


async def test_cold_worker_and_api_requests_share_one_active_job(withdrawals, monkeypatch):
    service, _ = withdrawals
    jobs, gate = RefreshJobService(), asyncio.Event()
    original = service.sync

    async def held(**kwargs):
        await gate.wait()
        return await original(**kwargs)

    monkeypatch.setattr(service, "sync", held)
    first, second = await service.view("ETH", jobs), await service.view("ETH", jobs)
    assert first.refresh_job_id == second.refresh_job_id and len(jobs._tasks) == 1
    assert (await service.view("BTC", jobs)).status == "not_applicable"
    gate.set()
    assert (await jobs.wait(first.refresh_job_id, timeout_seconds=4)).status == "success"
    assert (await service.view("ETH", jobs)).refresh_job_id is None
    await jobs.shutdown()


async def test_finality_buffer_new_window_and_immutable_historical_read(withdrawals):
    service, state = withdrawals
    await service.sync()
    old = await read(service)
    jobs = RefreshJobService()
    state["at"] = NOW.replace(hour=8, minute=19)
    assert (await service.view("ETH", jobs)).refresh_job_id is None
    state.update(at=NOW.replace(hour=8, minute=20), shift=14400)
    view = await service.view("ETH", jobs)
    assert view.status == "stale_revalidating" and view.records == old.records
    assert (await jobs.wait(view.refresh_job_id, timeout_seconds=4)).status == "success"
    assert (await read(service)).records[0].fact.event_time.hour == 8
    assert (await read(service, as_of=NOW)).records == old.records
    await jobs.shutdown()


async def test_failed_archive_retains_published_window(withdrawals, publisher, monkeypatch):
    service, state = withdrawals
    await service.sync()
    old = await read(service)
    state.update(at=NOW + timedelta(minutes=1), kind="many")
    with monkeypatch.context() as patch:
        patch.setattr(
            publisher.documents,
            "put",
            lambda _: (_ for _ in ()).throw(
                ResearchArchiveError("research_archive_quota_exceeded")
            ),
        )
        result = await service.sync()
    assert result["error_code"] == "research_archive_quota_exceeded"
    assert (await read(service)).records == old.records


async def test_future_naive_and_non_eth_do_not_create_network_work(withdrawals):
    service, state = withdrawals
    for point in [NOW.replace(tzinfo=None), NOW + timedelta(seconds=1)]:
        with pytest.raises(ValueError):
            await read(service, as_of=point)
    for asset in ["BTC", "HYPE", "OKB"]:
        assert (await service.view(asset, RefreshJobService())).status == "not_applicable"
    assert not state["sessions"]
    assert target_window(NOW.replace(hour=0, minute=19)).day == 19


async def test_cancellation_joins_admitted_disk_pack_and_protects_its_originals(
    withdrawals, publisher, monkeypatch, tmp_path
):
    service, _ = withdrawals
    entered, release = threading.Event(), threading.Event()
    original = publisher.documents.put

    def held(body):
        entered.set()
        if not release.wait(3):
            raise OSError("test disk timeout")
        return original(body)

    monkeypatch.setattr(publisher.documents, "put", held)
    task = asyncio.create_task(service.sync())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    async with publisher.database.session_factory() as session:
        row = await session.scalar(select(EventStore).where(EventStore.source == SOURCE))
        assert row.payload["error_code"] == "eth_withdrawal_cancelled"
        assert row.payload["archived_packet_count"] == row.payload["packet_count"] == 32
        assert len(row.payload["archive_document_hashes"]) == 1
        assert not row.payload["fact_ids"]
    assert not inventory_archive(tmp_path / "publication.db", publisher.documents.root).issues


async def test_source_and_replay_do_not_hold_sqlite_writer(withdrawals, publisher, monkeypatch):
    service, _ = withdrawals
    entered, release = asyncio.Event(), asyncio.Event()
    factory = service.client_factory

    def held_factory(**kwargs):
        client = factory(**kwargs)
        fetch = client.fetch

        async def held():
            entered.set()
            await release.wait()
            return await fetch()

        client.fetch = held
        return client

    monkeypatch.setattr(service, "client_factory", held_factory)
    task = asyncio.create_task(service.sync())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        # An unrelated short writer must still enter while source I/O is held.
        async with asyncio.timeout(1):
            async with publisher.database.writer_session():
                pass
        release.set()
        assert (await task)["status"] == "ready"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
