"""Complete structure state shares a bounded, root-last immutable DAG."""

import json

import pytest
from test_research_envelope import envelope_history
from test_research_swing import prefix
from test_research_swing_lifecycle import lifecycle

from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_structure_archive import StructureArchiveStore
from app.schemas.research_envelope import EnvelopeFrame, envelope_frame_id
from app.schemas.research_structure_publication import StructureArchiveRoot
from app.services.research_envelope import build_envelope_frame
from app.services.research_structure_archive import load_structure_archive, save_structure_archive


@pytest.fixture
def archive(tmp_path):
    return StructureArchiveStore(
        ResearchDocumentStore(
            tmp_path / "documents", max_storage_bytes=64 * 1024 * 1024, min_free_bytes=0
        )
    )


def payload(history=None):
    source = lifecycle(history or envelope_history())
    return source, build_envelope_frame(source)


def test_complete_state_roundtrip_and_identical_retry_reuse_every_document(archive):
    source, envelope = payload()
    identity = save_structure_archive(archive, source, envelope)
    assert load_structure_archive(archive, identity) == (source, envelope)
    before = {p: p.stat().st_mtime_ns for p in archive.documents.root.rglob("*.json.gz")}
    assert save_structure_archive(archive, source, envelope) == identity
    assert {p: p.stat().st_mtime_ns for p in archive.documents.root.rglob("*.json.gz")} == before
    root = StructureArchiveRoot.model_validate_json(archive.documents.get(identity))
    assert archive.get(identity, expected_checkpoint_document=root.checkpoint_document) == (
        source,
        envelope,
    )
    with pytest.raises(ValueError, match="checkpoint_binding"):
        archive.get(identity, expected_checkpoint_document="0" * 64)


def test_unchanged_full_chunks_are_reused_on_append_without_changing_old_root(archive):
    history = envelope_history()
    source, envelope = payload(prefix(history, 70))
    first = save_structure_archive(archive, source, envelope)
    before = archive.documents.get(first)
    complete = save_structure_archive(archive, *payload(history))
    a = StructureArchiveRoot.model_validate_json(before)
    b = StructureArchiveRoot.model_validate_json(archive.documents.get(complete))
    assert a.arrays["candles"].documents[0] == b.arrays["candles"].documents[0]
    assert a.arrays["candles"].documents[-1] != b.arrays["candles"].documents[-1]
    assert archive.documents.get(first) == before
    assert load_structure_archive(archive, first) == (source, envelope)


@pytest.mark.parametrize("mutation", ["market", "lineage", "index", "kind", "missing", "content"])
def test_wrong_scope_or_missing_or_corrupt_leaf_is_rejected(archive, mutation):
    identity = save_structure_archive(archive, *payload())
    root = json.loads(archive.documents.get(identity))
    leaf_id = root["arrays"]["candles"]["documents"][0]
    leaf = json.loads(archive.documents.get(leaf_id))
    if mutation == "missing":
        archive.documents._path(leaf_id).unlink()
    elif mutation == "market":
        leaf["series"]["product"] = "SWAP"
    elif mutation == "lineage":
        leaf["lineage_id"] = "b" * 64
    elif mutation == "index":
        leaf["index"] = 99
    elif mutation == "kind":
        leaf["kind"] = "models"
    elif mutation == "content":
        leaf["records"][0]["volume"] = "999"
    if mutation != "missing":
        root["arrays"]["candles"]["documents"][0] = archive.documents.put(json.dumps(leaf).encode())
        identity = archive.documents.put(json.dumps(root).encode())
    with pytest.raises(ValueError):
        load_structure_archive(archive, identity)


def test_common_budget_includes_checkpoint_and_failed_admission_preserves_old_root(archive):
    source, envelope = payload()
    identity = save_structure_archive(archive, source, envelope)
    tiny = StructureArchiveStore(archive.documents, max_restore_bytes=1)
    with pytest.raises(ValueError, match="restore_budget"):
        tiny.get(identity)
    with pytest.raises(ValueError, match="restore_budget"):
        tiny.put(source, envelope)
    assert load_structure_archive(archive, identity) == (source, envelope)
    for budget in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="budget_invalid"):
            StructureArchiveStore(archive.documents, max_restore_bytes=budget)


def test_unknown_arrays_and_cross_frame_binding_are_not_accepted(archive):
    source, envelope = payload()
    different = envelope.model_dump(mode="json")
    different["lineage_id"] = "b" * 64
    different["frame_id"] = envelope_frame_id(different)
    with pytest.raises(ValueError, match="scope_mismatch"):
        archive.put(source, EnvelopeFrame.model_validate(different))
    identity = save_structure_archive(archive, source, envelope)
    root = json.loads(archive.documents.get(identity))
    root["arrays"]["unknown"] = root["arrays"]["candles"]
    identity = archive.documents.put(json.dumps(root).encode())
    with pytest.raises(ValueError):
        archive.get(identity)
