"""Published source identity, real writer clocks, LKG, CAS and atomic head changes."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_research_publication import Client
from test_research_publication import publisher as publisher
from test_research_swing import prefix, swing_history

from app.db.models.eventing import EventOutbox, EventStore
from app.db.models.market import PageSnapshotCache
from app.repositories.research_swing_checkpoints import SwingCheckpointStore
from app.repositories.research_swing_publications import (
    ATTEMPT_EVENT,
    HEAD_EVENT,
    SWING_EVENT,
    SwingPublicationRepository,
)
from app.services.research_swing_continuation import load_swing_checkpoint
from app.services.research_swing_publication import SwingPublicationError, SwingPublicationService


@pytest.fixture
def swings(publisher):
    return SwingPublicationService(
        publisher.database, publisher, SwingCheckpointStore(publisher.documents)
    )


async def price(swings, payload):
    await swings.prices.refresh(payload.series, client=Client(swings.prices, payload))
    return (await swings.prices.read(payload.series))[0]


async def count(swings, kind):
    async with swings.database.session_factory() as session:
        return await session.scalar(
            select(func.count()).select_from(EventStore).where(EventStore.event_type == kind)
        )


async def test_first_publication_is_known_at_actual_writer_time_not_historical_confirmation(swings):
    history = swing_history()
    source = await price(swings, history)
    before = datetime.now(timezone.utc)
    result = await swings.refresh(history.series)
    item = result.publication
    assert result.status == "ready"
    assert before <= item.published_at <= datetime.now(timezone.utc)
    assert item.price_snapshot_id == source.snapshot_id
    assert item.source_input_hash == source.analysis.input_hash
    assert item.history_document == source.history_document
    assert item.published_at >= item.reconstructed_at >= item.as_of >= source.published_at
    assert item.mode == "initial"
    assert item.knowledge_basis == "historical_reconstruction_first_published_now"
    assert item.layers[0].latest_anchors
    state = load_swing_checkpoint(swings.checkpoints, item.checkpoint_document)
    assert state.context.frame_id == item.frame_id
    before_known = await swings.read(
        history.series, as_of=item.published_at - timedelta(microseconds=1)
    )
    assert before_known.status == "missing" and before_known.publication is None
    assert (await swings.read(history.series, as_of=item.published_at)).publication == item
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 1
    async with swings.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_reads_are_compact_read_only_and_do_not_touch_sources_checkpoints_or_rebuild(
    swings, monkeypatch
):
    history = swing_history()
    await price(swings, history)
    original = await swings.refresh(history.series)
    before = [await count(swings, kind) for kind in (SWING_EVENT, HEAD_EVENT, ATTEMPT_EVENT)]

    def forbidden(*_, **__):
        pytest.fail("read must not do source/checkpoint I/O or create work")

    monkeypatch.setattr(swings.prices, "read", forbidden)
    monkeypatch.setattr(swings.prices, "history", forbidden)
    monkeypatch.setattr(swings.checkpoints, "get", forbidden)
    monkeypatch.setattr(swings, "_prepare", forbidden)
    current = await swings.read(history.series)
    assert current.publication == original.publication and current.head == original.head
    assert [
        await count(swings, kind) for kind in (SWING_EVENT, HEAD_EVENT, ATTEMPT_EVENT)
    ] == before


async def test_unchanged_recheck_preserves_publication_and_head_and_only_appends_availability(
    swings,
):
    history = swing_history()
    await price(swings, history)
    first = await swings.refresh(history.series)
    second = await swings.refresh(history.series)
    assert second.publication == first.publication and second.head == first.head
    assert second.attempt.status == "unchanged"
    assert second.attempt.sequence == first.attempt.sequence + 1
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 1
    assert await count(swings, ATTEMPT_EVENT) == 2


async def test_continuation_revision_and_reversion_keep_lineage_and_first_publication(
    swings,
):
    full = swing_history(knots=(130, 118, 160, 100, 148, 106) * 4)
    original = prefix(full, 96)
    await price(swings, original)
    first = await swings.refresh(full.series)
    await price(swings, full.model_copy(update={"candles": full.candles[90:130]}))
    continued = await swings.refresh(full.series)
    assert continued.publication.mode == "continuation"
    assert continued.publication.lineage_id == first.publication.lineage_id
    assert continued.publication.closed_bars == 130
    assert continued.publication.previous_snapshot_id == first.publication.snapshot_id
    baseline = prefix(full, 130)
    bars = list(baseline.candles)
    bars[50] = bars[50].model_copy(update={"high": bars[50].high + Decimal("0.1")})
    await price(swings, baseline.model_copy(update={"candles": tuple(bars)}))
    corrected = await swings.refresh(full.series)
    assert corrected.publication.mode == "source_revision"
    assert corrected.publication.lineage_id != continued.publication.lineage_id
    await price(swings, baseline)
    returned = await swings.refresh(full.series)
    assert returned.publication == continued.publication
    assert returned.head.head_id != continued.head.head_id
    assert returned.head.sequence == corrected.head.sequence + 1
    assert returned.head.observed_at >= corrected.head.observed_at
    assert await count(swings, SWING_EVENT) == 3
    assert (
        await swings.read(full.series, as_of=continued.publication.published_at)
    ).publication == continued.publication


async def test_missing_source_or_archive_never_replaces_lkg_with_an_empty_market_result(swings):
    history = swing_history()
    with pytest.raises(SwingPublicationError, match="price_head_unavailable"):
        await swings.refresh(history.series)
    missing = await swings.read(history.series)
    assert missing.status == "missing" and missing.publication is None
    assert missing.attempt.status == "unavailable"
    source = await price(swings, history)
    good = await swings.refresh(history.series)
    swings.prices.documents._path(source.history_document).unlink()
    with pytest.raises(SwingPublicationError, match="input_or_archive_invalid"):
        await swings.refresh(history.series)
    failed = await swings.read(history.series)
    assert failed.status == "last_known_good"
    assert failed.publication == good.publication and failed.head == good.head
    assert failed.attempt.status == "unavailable"
    assert failed.attempt.price_snapshot_id == source.snapshot_id


@pytest.mark.parametrize("aba", [False, True])
async def test_source_change_during_computation_cannot_publish_even_if_source_id_returns(
    swings, monkeypatch, aba
):
    history = swing_history()
    await price(swings, history)
    prepared, release = asyncio.Event(), asyncio.Event()
    original = swings._prepare

    async def hold(series):
        value = await original(series)
        prepared.set()
        await release.wait()
        return value

    monkeypatch.setattr(swings, "_prepare", hold)
    task = asyncio.create_task(swings.refresh(history.series))
    await asyncio.wait_for(prepared.wait(), 5)
    bars = list(history.candles)
    bars[-1] = bars[-1].model_copy(update={"high": bars[-1].high + Decimal("0.1")})
    await price(swings, history.model_copy(update={"candles": tuple(bars)}))
    if aba:
        await price(swings, history)
    release.set()
    with pytest.raises(SwingPublicationError, match="source_head_changed"):
        await task
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 0
    assert (await swings.read(history.series)).status == "missing"


async def test_two_publishers_with_the_same_source_deduplicate_at_the_transaction_boundary(
    swings, monkeypatch
):
    history = swing_history()
    await price(swings, history)
    second = SwingPublicationService(swings.database, swings.prices, swings.checkpoints)
    ready, release = [], asyncio.Event()
    for service in (swings, second):
        original = service._prepare

        async def hold(series, original=original):
            result = await original(series)
            ready.append(result)
            if len(ready) == 2:
                release.set()
            await release.wait()
            return result

        monkeypatch.setattr(service, "_prepare", hold)
    a, b = await asyncio.gather(swings.refresh(history.series), second.refresh(history.series))
    assert a.publication == b.publication and a.head == b.head
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 1
    assert not swings.database._write_lock.locked()


async def test_failed_head_insert_rolls_back_new_publication_and_closes_writer(swings, monkeypatch):
    history = swing_history()
    await price(swings, history)
    original = SwingPublicationRepository.append_head

    async def fail(*_, **__):
        raise ValueError("injected head failure")

    monkeypatch.setattr(SwingPublicationRepository, "append_head", fail)
    with pytest.raises(SwingPublicationError):
        await swings.refresh(history.series)
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 0
    assert not swings.database._write_lock.locked()
    monkeypatch.setattr(SwingPublicationRepository, "append_head", original)
    assert (await swings.refresh(history.series)).status == "ready"


async def test_cancelled_preparation_does_not_publish_or_leave_a_writer_owner(swings, monkeypatch):
    history = swing_history()
    await price(swings, history)
    ready = asyncio.Event()

    async def hold(_):
        ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(swings, "_prepare", hold)
    task = asyncio.create_task(swings.refresh(history.series))
    await ready.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 0
    assert swings.database._writer_owner is None


async def test_equal_writer_clocks_still_order_heads_and_attempts_by_sequence(swings, monkeypatch):
    from app.services import research_swing_publication as module

    history = swing_history()
    await price(swings, history)
    at = datetime.now(timezone.utc) + timedelta(seconds=10)
    monkeypatch.setattr(module, "_now", lambda: at)
    first = await swings.refresh(history.series)
    bars = list(history.candles)
    bars[-1] = bars[-1].model_copy(update={"high": bars[-1].high + Decimal("0.1")})
    await price(swings, history.model_copy(update={"candles": tuple(bars)}))
    second = await swings.refresh(history.series)
    assert first.head.observed_at == second.head.observed_at == at
    assert second.head.sequence == first.head.sequence + 1
    assert (await swings.read(history.series)).publication == second.publication
    assert second.attempt.sequence == first.attempt.sequence + 1


@pytest.mark.parametrize("metadata", [{}, {"change_attempt_id": "research-attempt:" + "0" * 32}])
async def test_missing_or_unbacked_price_transition_cannot_commit_a_swing_head(swings, metadata):
    history = swing_history()
    await price(swings, history)
    async with swings.database.writer_session() as session:
        row = await session.scalar(select(PageSnapshotCache))
        row.meta_json = metadata
    with pytest.raises(SwingPublicationError):
        await swings.refresh(history.series)
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 0


async def test_decimal_spelling_changes_source_identity_while_swing_evidence_stays_equal(
    swings,
):
    history = swing_history()
    await price(swings, history)
    first = await swings.refresh(history.series)
    data = history.model_dump(mode="json")
    for bar in data["candles"]:
        for name in ("open", "high", "low", "close", "volume", "quote_volume"):
            bar[name] = format(Decimal(bar[name]), ".8f")
    await price(swings, type(history).model_validate(data))
    second = await swings.refresh(history.series)
    assert second.publication.price_snapshot_id != first.publication.price_snapshot_id
    assert second.publication.snapshot_id != first.publication.snapshot_id
    assert second.publication.frame_id == first.publication.frame_id
    assert second.publication.lineage_id == first.publication.lineage_id
    assert second.publication.layers == first.publication.layers


async def test_invalid_newest_head_falls_back_to_a_valid_immutable_lkg(swings):
    history = swing_history()
    await price(swings, history)
    first = await swings.refresh(history.series)
    bars = list(history.candles)
    bars[-1] = bars[-1].model_copy(update={"high": bars[-1].high + Decimal("0.1")})
    await price(swings, history.model_copy(update={"candles": tuple(bars)}))
    second = await swings.refresh(history.series)
    async with swings.database.writer_session() as session:
        row = await session.get(EventStore, second.head.head_id)
        row.payload = {**row.payload, "snapshot_id": "research-swing:" + "0" * 64}
    recovered = await swings.read(history.series)
    assert recovered.status == "last_known_good"
    assert recovered.publication == first.publication and recovered.head == first.head
    assert recovered.error_code == "swing_stored_record_invalid"


async def test_reconstruction_runs_outside_the_writer_and_does_not_block_reads(swings, monkeypatch):
    import threading

    from app.services import research_swing_publication as module

    history = swing_history()
    await price(swings, history)
    started, release = threading.Event(), threading.Event()
    original = module._initial_checkpoint

    def hold(*args, **kwargs):
        assert swings.database._writer_owner is None
        started.set()
        if not release.wait(5):
            raise AssertionError("test did not release worker")
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "_initial_checkpoint", hold)
    task = asyncio.create_task(swings.refresh(history.series))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert (await asyncio.wait_for(swings.read(history.series), 1)).status == "missing"
    finally:
        release.set()
    assert (await task).status == "ready"


async def test_gapped_published_price_input_keeps_the_old_swing_publication(swings):
    history = swing_history()
    await price(swings, history)
    good = await swings.refresh(history.series)
    async with swings.database.writer_session() as session:
        row = await session.scalar(select(PageSnapshotCache))
        row.meta_json = {**row.meta_json, "last_full_refresh_at": "2000-01-01T00:00:00+00:00"}
    broken = history.model_copy(update={"candles": history.candles[:40] + history.candles[41:]})
    await price(swings, broken)
    with pytest.raises(SwingPublicationError, match="input_or_archive_invalid"):
        await swings.refresh(history.series)
    current = await swings.read(history.series)
    assert current.status == "last_known_good" and current.publication == good.publication


async def test_storage_failure_rolls_back_and_records_on_a_new_session(swings, monkeypatch):
    from sqlalchemy.exc import OperationalError

    history = swing_history()
    await price(swings, history)
    sessions = []
    original = SwingPublicationRepository.append_attempt

    async def fail(repository, *_, **__):
        sessions.append(repository.session)
        raise OperationalError("injected insert", {}, Exception("injected storage failure"))

    async def attempt(repository, *args, **kwargs):
        sessions.append(repository.session)
        return await original(repository, *args, **kwargs)

    monkeypatch.setattr(SwingPublicationRepository, "append_head", fail)
    monkeypatch.setattr(SwingPublicationRepository, "append_attempt", attempt)
    with pytest.raises(SwingPublicationError, match="storage_unavailable"):
        await swings.refresh(history.series)
    assert len(sessions) == 2 and sessions[0] is not sessions[1]
    assert not sessions[0].in_transaction() and not sessions[1].in_transaction()
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 0
    assert (await swings.read(history.series)).attempt.error_code == "swing_storage_unavailable"


async def test_cancelling_checkpoint_io_cannot_publish_a_late_head(swings, monkeypatch):
    import threading

    from app.services import research_swing_publication as module

    history = swing_history()
    await price(swings, history)
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = module.save_swing_checkpoint

    def hold(*args, **kwargs):
        started.set()
        if not release.wait(5):
            raise AssertionError("test did not release archive")
        try:
            return original(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(module, "save_swing_checkpoint", hold)
    task = asyncio.create_task(swings.refresh(history.series))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 5)
    assert await count(swings, SWING_EVENT) == await count(swings, HEAD_EVENT) == 0


async def test_restore_rejects_a_checkpoint_from_another_publication(swings):
    history = swing_history()
    await price(swings, history)
    first = await swings.refresh(history.series)
    bars = list(history.candles)
    bars[-1] = bars[-1].model_copy(update={"high": bars[-1].high + Decimal("0.1")})
    await price(swings, history.model_copy(update={"candles": tuple(bars)}))
    second = await swings.refresh(history.series)
    async with swings.database.writer_session() as session:
        row = await session.get(EventStore, second.publication.snapshot_id)
        row.payload = {**row.payload, "checkpoint_document": first.publication.checkpoint_document}
    with pytest.raises(SwingPublicationError, match="input_or_archive_invalid"):
        await swings.refresh(history.series)
    assert await count(swings, SWING_EVENT) == 2


async def test_late_superseded_job_cannot_downgrade_a_newer_successful_head(swings, monkeypatch):
    history = swing_history()
    await price(swings, history)
    other = SwingPublicationService(swings.database, swings.prices, swings.checkpoints)
    ready, release = asyncio.Event(), asyncio.Event()
    prepare = swings._prepare

    async def hold(series):
        result = await prepare(series)
        ready.set()
        await release.wait()
        return result

    monkeypatch.setattr(swings, "_prepare", hold)
    old_task = asyncio.create_task(swings.refresh(history.series))
    await asyncio.wait_for(ready.wait(), 5)
    bars = list(history.candles)
    bars[-1] = bars[-1].model_copy(update={"high": bars[-1].high + Decimal("0.1")})
    await price(other, history.model_copy(update={"candles": tuple(bars)}))
    newest = await other.refresh(history.series)
    release.set()
    with pytest.raises(SwingPublicationError, match="source_head_changed"):
        await old_task
    current = await other.read(history.series)
    assert current.publication == newest.publication and current.head == newest.head
    assert current.status == "ready"
    assert current.attempt.status == "superseded" and current.error_code is None


@pytest.mark.parametrize("new_head", [False, True])
@pytest.mark.parametrize("newer_failure", [False, True])
async def test_late_input_error_cannot_override_a_newer_successful_check(
    swings, monkeypatch, new_head, newer_failure
):
    history = swing_history()
    await price(swings, history)
    await swings.refresh(history.series)
    other = SwingPublicationService(swings.database, swings.prices, swings.checkpoints)
    ready, release = asyncio.Event(), asyncio.Event()

    async def fail_after_newer_check(*args):
        ready.set()
        await release.wait()
        raise ValueError("late failure from old input read")

    monkeypatch.setattr(swings, "_prepare_source", fail_after_newer_check)
    task = asyncio.create_task(swings.refresh(history.series))
    await asyncio.wait_for(ready.wait(), 5)
    if new_head:
        bars = list(history.candles)
        bars[-1] = bars[-1].model_copy(update={"high": bars[-1].high + Decimal("0.1")})
        await price(other, history.model_copy(update={"candles": tuple(bars)}))
    good = await other.refresh(history.series)
    if newer_failure:

        async def failed(_):
            raise SwingPublicationError("swing_storage_unavailable")

        monkeypatch.setattr(other, "_prepare", failed)
        with pytest.raises(SwingPublicationError, match="storage_unavailable"):
            await other.refresh(history.series)
    release.set()
    with pytest.raises(SwingPublicationError, match="input_or_archive_invalid"):
        await task
    current = await other.read(history.series)
    assert current.publication == good.publication and current.head == good.head
    assert current.attempt.status == "superseded"
    assert current.status == ("last_known_good" if newer_failure else "ready")
    assert current.error_code == ("swing_storage_unavailable" if newer_failure else None)
