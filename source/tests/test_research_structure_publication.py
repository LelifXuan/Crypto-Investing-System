"""The existing publisher atomically publishes source and all derived structures."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import OperationalError
from test_research_envelope import envelope_history
from test_research_publication import publisher as publisher
from test_research_swing import prefix
from test_research_swing_inventory import inventory
from test_research_swing_publication import count, price

from app.db.models.eventing import EventStore
from app.repositories.research_swing_checkpoints import SwingCheckpointStore
from app.repositories.research_swing_publications import (
    HEAD_EVENT,
    SWING_EVENT,
    SwingPublicationRepository,
)
from app.schemas.research_structure_publication import StructureArchiveRoot
from app.services.research_structure_archive import (
    load_structure_archive,
    validate_structure_archive,
)
from app.services.research_swing_publication import SwingPublicationError, SwingPublicationService


@pytest.fixture
def structures(publisher):
    return SwingPublicationService(
        publisher.database,
        publisher,
        SwingCheckpointStore(publisher.documents),
        include_structure=True,
    )


async def test_one_publication_binds_complete_archive_compact_evidence_and_real_first_clock(
    structures,
):
    history = envelope_history()
    await price(structures, history)
    start = datetime.now(timezone.utc)
    result = await structures.refresh(history.series)
    item = result.publication
    assert start <= item.published_at <= datetime.now(timezone.utc)
    assert item.structure.models and item.structure.reference_scopes
    assert item.interpretation == "structural_observations_not_trade_permission"
    lifecycle, envelope = load_structure_archive(
        structures.structures,
        item.structure.archive_document,
        checkpoint_document=item.checkpoint_document,
    )
    validate_structure_archive(item, lifecycle, envelope)
    assert await count(structures, SWING_EVENT) == await count(structures, HEAD_EVENT) == 1
    assert (
        await structures.read(history.series, as_of=item.published_at - timedelta(microseconds=1))
    ).publication is None
    assert (await structures.read(history.series, as_of=item.published_at)).publication == item


async def test_compact_read_never_opens_structure_archives_sources_or_computes(
    structures, monkeypatch
):
    history = envelope_history()
    await price(structures, history)
    result = await structures.refresh(history.series)

    def forbidden(*args, **kwargs):
        pytest.fail("compact read attempted source or archive I/O")

    for target, name in (
        (structures.prices, "read"),
        (structures.prices, "history"),
        (structures.structures, "get"),
        (structures.checkpoints, "get"),
    ):
        monkeypatch.setattr(target, name, forbidden)
    assert (await structures.read(history.series)).publication == result.publication


async def test_legacy_upgrade_and_subsequent_legacy_caller_cannot_drop_structure(structures):
    history = envelope_history()
    legacy = SwingPublicationService(structures.database, structures.prices, structures.checkpoints)
    await price(structures, prefix(history, 70))
    old = await legacy.refresh(history.series)
    async with structures.database.session_factory() as session:
        old_payload = (await session.get(EventStore, old.publication.snapshot_id)).payload.copy()
    upgraded = await structures.refresh(history.series)
    assert upgraded.publication.mode == "protocol_upgrade" and upgraded.publication.structure
    assert upgraded.publication.snapshot_id != old.publication.snapshot_id
    assert upgraded.publication.lineage_id != old.publication.lineage_id
    await price(structures, history)
    continued = await legacy.refresh(history.series)
    assert continued.publication.structure and continued.publication.mode == "continuation"
    assert continued.publication.lineage_id == upgraded.publication.lineage_id
    async with structures.database.session_factory() as session:
        assert (await session.get(EventStore, old.publication.snapshot_id)).payload == old_payload


async def test_continuation_correction_reappearance_and_unchanged_keep_first_publication(
    structures,
):
    history = envelope_history()
    await price(structures, prefix(history, 70))
    first = await structures.refresh(history.series)
    await price(structures, history)
    complete = await structures.refresh(history.series)
    assert complete.publication.lineage_id == first.publication.lineage_id
    bars = list(history.candles)
    bars[45] = bars[45].model_copy(update={"high": bars[45].high + Decimal("0.1")})
    await price(structures, history.model_copy(update={"candles": tuple(bars)}))
    changed = await structures.refresh(history.series)
    assert changed.publication.mode == "source_revision"
    assert changed.publication.lineage_id != complete.publication.lineage_id
    await price(structures, history)
    returned = await structures.refresh(history.series)
    assert returned.publication == complete.publication
    assert returned.head.head_id != complete.head.head_id
    again = await structures.refresh(history.series)
    assert again.publication == returned.publication and again.head == returned.head
    assert again.attempt.status == "unchanged"


async def test_archive_failure_keeps_complete_lkg_and_rollback_has_no_partial_head(
    structures, monkeypatch
):
    history = envelope_history()
    await price(structures, prefix(history, 70))
    first = await structures.refresh(history.series)
    await price(structures, history)

    def failure(*args, **kwargs):
        raise ValueError("archive_admission_failed")

    monkeypatch.setattr(structures.structures, "put", failure)
    with pytest.raises(SwingPublicationError):
        await structures.refresh(history.series)
    result = await structures.read(history.series)
    assert result.status == "last_known_good" and result.publication == first.publication
    assert await count(structures, SWING_EVENT) == await count(structures, HEAD_EVENT) == 1


async def test_complete_structure_dag_is_protected_and_missing_leaf_blocks_inventory(structures):
    history = envelope_history()
    await price(structures, history)
    result = await structures.refresh(history.series)
    packet = result.publication.structure
    root = StructureArchiveRoot.model_validate_json(
        structures.prices.documents.get(packet.archive_document)
    )
    ids = {packet.archive_document, root.checkpoint_document}
    ids.update(d for array in root.arrays.values() for d in array.documents)
    report = inventory(structures)
    assert report.status == "ready" and not report.issues
    objects = {o.sha256: o for o in report.objects}
    assert all(objects[d].status == "protected" for d in ids)
    structures.prices.documents._path(root.arrays["candles"].documents[0]).unlink()
    broken = inventory(structures)
    assert broken.status == "blocked" and not broken.deletion_supported
    assert (await structures.read(history.series)).publication == result.publication


async def test_cpu_archive_preparation_is_outside_writer_and_source_cas_rejects_late_bundle(
    structures,
):
    history = envelope_history()
    await price(structures, prefix(history, 70))
    first = await structures.refresh(history.series)
    started, release = asyncio.Event(), asyncio.Event()
    original = structures._prepare

    async def held(series):
        result = await original(series)
        assert structures.database._writer_owner is not asyncio.current_task()
        started.set()
        await release.wait()
        return result

    structures._prepare = held
    late = asyncio.create_task(structures.refresh(history.series))
    await asyncio.wait_for(started.wait(), 10)
    await price(structures, history)
    other = SwingPublicationService(
        structures.database, structures.prices, structures.checkpoints, include_structure=True
    )
    newer = await other.refresh(history.series)
    release.set()
    with pytest.raises(SwingPublicationError, match="source_head_changed"):
        await late
    final = await structures.read(history.series)
    assert final.status == "ready" and final.publication == newer.publication
    assert final.attempt.status == "superseded" and final.publication != first.publication


async def test_sql_failure_after_full_publication_insert_rolls_back_bundle_and_head_together(
    structures, monkeypatch
):
    history = envelope_history()
    await price(structures, prefix(history, 70))
    old = await structures.refresh(history.series)
    await price(structures, history)

    def failed(*args, **kwargs):
        raise OperationalError("test full bundle head", {}, Exception("fixture write failure"))

    monkeypatch.setattr(SwingPublicationRepository, "append_head", failed)
    with pytest.raises(SwingPublicationError, match="storage_unavailable"):
        await structures.refresh(history.series)
    current = await structures.read(history.series)
    assert current.status == "last_known_good" and current.publication == old.publication
    assert await count(structures, SWING_EVENT) == await count(structures, HEAD_EVENT) == 1
