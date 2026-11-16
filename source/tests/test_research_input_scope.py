"""Request reuse preserves exact results, integrity and known-time isolation."""

import asyncio
import threading
from collections import Counter
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_research_historical_inputs import setup_prices
from test_research_publication import publisher as publisher
from test_research_temporal import CLOSE, counts, publish

from app.schemas.research import ResearchHistory
from app.services import research_observations
from app.services.research_input_scope import input_scope
from app.services.research_observations import ResearchObservationService


async def test_full_observation_reuses_inputs_without_changing_bytes_or_writing(
    publisher, monkeypatch
):
    _, day, four = await setup_prices(publisher)
    cutoff = CLOSE + timedelta(minutes=1)
    service = ResearchObservationService(publisher, clock=lambda: cutoff)
    arguments = dict(
        asset="BTC",
        product="SPOT",
        snapshot_id=four.snapshot_id,
        day_snapshot_id=day.snapshot_id,
        as_of=cutoff,
        include_context=True,
        include_historical=True,
        include_momentum=True,
        include_classic=True,
        include_indicator_context=True,
        include_horizons=True,
    )
    before = await counts(publisher)
    with monkeypatch.context() as plain:
        plain.setattr(research_observations, "input_scope", lambda original: original)
        expected = await service.read(**arguments)

    reads = Counter()
    original = publisher.documents.get

    def counted(digest):
        reads[digest] += 1
        return original(digest)

    monkeypatch.setattr(publisher.documents, "get", counted)
    actual = await service.read(**arguments)
    assert actual.model_dump_json() == expected.model_dump_json()
    assert len(reads) >= 3 and set(reads.values()) == {1}
    once = reads.copy()
    # Reusing the service must still start a fresh verification scope.
    assert (await service.read(**arguments)).model_dump_json() == expected.model_dump_json()
    assert reads == Counter({key: value * 2 for key, value in once.items()})
    assert await counts(publisher) == before


@pytest.mark.parametrize("changed", ["archive", "analysis"])
async def test_same_snapshot_id_cannot_reuse_a_different_input_contract(publisher, changed):
    snapshot, _ = await publish(publisher, CLOSE)
    reader = input_scope(publisher)
    await reader.history(snapshot)
    altered = snapshot.model_copy(
        update={"history_document": "0" * 64}
        if changed == "archive"
        else {
            "analysis": snapshot.analysis.model_copy(update={"source_url": "https://invalid.test"})
        }
    )
    with pytest.raises(ValueError):
        await reader.history(altered)


@pytest.mark.parametrize("changed", ["deleted", "corrupt"])
async def test_next_read_detects_archive_damage_and_failure_does_not_poison_retry(
    publisher, changed
):
    snapshot, _ = await publish(publisher, CLOSE)
    expected = await input_scope(publisher).history(snapshot)
    path = publisher.documents._path(snapshot.history_document)
    original = path.read_bytes()
    if changed == "deleted":
        path.unlink()
    else:
        path.write_bytes(b"corrupt")
    reader = input_scope(publisher)
    with pytest.raises(ValueError):
        await reader.history(snapshot)
    path.write_bytes(original)
    assert await reader.history(snapshot) == expected


async def test_reused_history_does_not_bypass_publication_known_time(publisher):
    snapshot, _ = await publish(publisher, CLOSE)
    reader = input_scope(publisher)
    assert await reader.snapshot(snapshot.snapshot_id, as_of=CLOSE) == snapshot
    await reader.history(snapshot)
    assert await reader.snapshot(snapshot.snapshot_id, as_of=CLOSE - timedelta(seconds=1)) is None


async def test_concurrent_consumers_verify_once_and_share_immutable_history(publisher, monkeypatch):
    snapshot, _ = await publish(publisher, CLOSE)
    original = publisher.history
    reads = []

    async def counted(snapshot):
        reads.append(snapshot.snapshot_id)
        await asyncio.sleep(0)
        return await original(snapshot)

    monkeypatch.setattr(publisher, "history", counted)
    reader = input_scope(publisher)
    results = await asyncio.gather(*(reader.history(snapshot) for _ in range(12)))
    assert reads == [snapshot.snapshot_id]
    assert all(history is results[0] for history in results)
    assert isinstance(results[0].candles, tuple)


async def test_cancelled_verification_releases_scope_for_later_consumers(publisher):
    snapshot, expected = await publish(publisher, CLOSE)
    entered, release = asyncio.Event(), asyncio.Event()

    async def waiting(_snapshot):
        entered.set()
        await release.wait()
        return expected

    reader = input_scope(SimpleNamespace(history=waiting))
    cancelled = asyncio.create_task(reader.history(snapshot))
    await entered.wait()
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    release.set()
    assert await asyncio.wait_for(reader.history(snapshot), timeout=1) == expected


async def test_exact_decimal_validation_runs_outside_the_request_event_loop(publisher, monkeypatch):
    snapshot, _ = await publish(publisher, CLOSE)
    event_loop_thread = threading.get_ident()
    validation_threads = []
    original = ResearchHistory.model_validate

    def checked(_cls, *args, **kwargs):
        validation_threads.append(threading.get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(ResearchHistory, "model_validate", classmethod(checked))
    result = await publisher.history(snapshot)
    assert result.candles and validation_threads
    assert all(identity != event_loop_thread for identity in validation_threads)


async def test_scope_retains_a_bounded_number_of_distinct_contracts(publisher, monkeypatch):
    snapshot, _ = await publish(publisher, CLOSE)
    reader = input_scope(publisher)
    reads = []
    original = publisher.history

    async def counted(value):
        reads.append(value.published_at)
        return await original(value)

    monkeypatch.setattr(publisher, "history", counted)
    for offset in range(6):
        await reader.history(
            snapshot.model_copy(update={"published_at": CLOSE + timedelta(seconds=offset)})
        )
    await reader.history(snapshot)
    assert len(reads) == 7
