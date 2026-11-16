"""All immutable checkpoint roots/leaves remain protected by published references."""

import json
from pathlib import Path

import pytest
from test_research_publication import publisher as publisher
from test_research_swing import swing_history
from test_research_swing_publication import price
from test_research_swing_publication import swings as swings

from app.db.models.eventing import EventStore
from app.schemas.research_swing_checkpoint import SwingCheckpointRoot
from app.services.research_archive_inventory import inventory_archive


def inventory(swings):
    engine = swings.database.session_factory.kw["bind"]
    return inventory_archive(Path(engine.url.database), swings.prices.documents.root)


async def test_publication_head_attempt_source_and_checkpoint_dag_are_all_protected(swings):
    history = swing_history()
    await price(swings, history)
    result = await swings.refresh(history.series)
    report = inventory(swings)
    assert report.status == "ready" and not report.issues
    root = SwingCheckpointRoot.model_validate_json(
        swings.prices.documents.get(result.publication.checkpoint_document)
    )
    arrays = [layer.anchors for layer in root.layers] + [
        root.transitions,
        root.ambiguous_bars,
        root.bar_hashes,
    ]
    documents = {result.publication.checkpoint_document, result.publication.history_document}
    documents.update(digest for array in arrays for digest in array.documents)
    actual = {obj.sha256: obj for obj in report.objects}
    assert documents <= actual.keys()
    assert all(
        actual[digest].status == "protected" and actual[digest].referenced_by
        for digest in documents
    )
    before = [obj.sha256 for obj in report.objects]
    assert [obj.sha256 for obj in inventory(swings).objects] == before


@pytest.mark.parametrize("part", ["root", "leaf"])
async def test_missing_checkpoint_part_blocks_review_and_does_not_delete_other_evidence(
    swings, part
):
    history = swing_history()
    await price(swings, history)
    result = await swings.refresh(history.series)
    digest = result.publication.checkpoint_document
    if part == "leaf":
        root = SwingCheckpointRoot.model_validate_json(swings.prices.documents.get(digest))
        digest = root.bar_hashes.documents[-1]
    swings.prices.documents._path(digest).unlink()
    report = inventory(swings)
    assert report.status == "blocked" and not report.deletion_supported
    assert any(item.code == "swing_checkpoint_invalid_or_unavailable" for item in report.issues)
    assert any(item.code == "referenced_archive_missing" for item in report.issues)
    assert (await swings.read(history.series)).publication == result.publication


async def test_valid_hash_with_wrong_market_leaf_is_blocked(swings):
    history = swing_history()
    await price(swings, history)
    result = await swings.refresh(history.series)
    documents = swings.prices.documents
    root = json.loads(documents.get(result.publication.checkpoint_document))
    identity = root["bar_hashes"]["documents"][-1]
    leaf = json.loads(documents.get(identity))
    leaf["series"]["product"] = "SWAP"
    root["bar_hashes"]["documents"][-1] = documents.put(json.dumps(leaf).encode())
    replacement = documents.put(json.dumps(root).encode())
    async with swings.database.writer_session() as session:
        row = await session.get(EventStore, result.publication.snapshot_id)
        row.payload = {**row.payload, "checkpoint_document": replacement}
    report = inventory(swings)
    assert report.status == "blocked"
    assert any(item.code == "swing_checkpoint_invalid_or_unavailable" for item in report.issues)


async def test_unknown_nested_fields_cannot_smuggle_unprotected_references(swings):
    history = swing_history()
    await price(swings, history)
    result = await swings.refresh(history.series)
    async with swings.database.writer_session() as session:
        row = await session.get(EventStore, result.publication.snapshot_id)
        row.payload = {**row.payload, "unknown_document_sha256": "0" * 64}
    report = inventory(swings)
    assert report.status == "blocked"
    assert any(item.code == "invalid_reference_root" for item in report.issues)
