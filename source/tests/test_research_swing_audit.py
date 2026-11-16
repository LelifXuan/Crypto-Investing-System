"""The offline audit proves causality, never past availability or profitability."""

import hashlib
from copy import deepcopy

import pytest
from test_research_classic import shape_projection

from app.repositories.research_documents import ResearchDocumentStore
from scripts.research_swing_audit import audit_swings, main, read_audit


def test_audit_checks_all_requested_prefixes_and_projection_against_the_same_model():
    snapshot, history = shape_projection("channel", length=240)
    before = deepcopy((snapshot, history))
    report = audit_swings(snapshot, history, reconstructed_at=snapshot.published_at, prefix_step=1)
    assert report["passed"] and report["failures"] == []
    assert report["prefix_comparisons"] == 240
    assert [w["requested_bars"] for w in report["display_windows"]] == [60, 120, 240, 480]
    assert {w["frame_id"] for w in report["display_windows"]} == {report["frame_id"]}
    assert report["qualification"] == "unvalidated_research_parameters"
    assert report["knowledge_basis"] == "historical_reconstruction_not_past_publications"
    assert report["publication_metadata"] == "supplied_snapshot_not_independently_authenticated"
    assert (snapshot, history) == before


@pytest.mark.parametrize("step", [0, -1, True, 1.5])
def test_bad_audit_step_is_rejected(step):
    snapshot, history = shape_projection("channel", length=100)
    with pytest.raises(ValueError, match="prefix_step_invalid"):
        audit_swings(snapshot, history, reconstructed_at=snapshot.published_at, prefix_step=step)


def test_audit_reads_content_addressed_archive_and_refuses_to_overwrite(tmp_path):
    snapshot, history = shape_projection("channel", length=100)
    documents = ResearchDocumentStore(
        tmp_path / "documents", max_storage_bytes=10_000_000, min_free_bytes=0
    )
    identity = documents.put(history.model_dump_json(exclude={"received_at"}).encode())
    snapshot = snapshot.model_copy(update={"history_document": identity})
    path = tmp_path / "snapshot.json"
    path.write_text(snapshot.model_dump_json(), encoding="utf-8")
    original = hashlib.sha256(path.read_bytes()).hexdigest()
    assert read_audit(path, documents.root, prefix_step=50)["passed"]
    output = tmp_path / "result.json"
    arguments = [
        "--snapshot",
        str(path),
        "--document-root",
        str(documents.root),
        "--output",
        str(output),
        "--prefix-step",
        "50",
    ]
    assert main(arguments) == 0
    with pytest.raises(FileExistsError):
        main(arguments)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == original
    (documents.root / identity[:2] / f"{identity}.json.gz").write_bytes(b"broken")
    with pytest.raises(ValueError, match="missing_or_corrupt"):
        read_audit(path, documents.root)
