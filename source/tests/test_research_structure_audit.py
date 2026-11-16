"""Offline coverage checks expose omissions without rewriting accepted evidence."""

import hashlib
from copy import deepcopy

import pytest
from test_research_classic import shape_projection

from app.repositories.research_documents import ResearchDocumentStore
from app.services.research_classic import classic_frame
from scripts.research_structure_audit import WINDOWS, audit_structure, main, read_audit


def test_audit_keeps_source_and_legacy_projection_and_explains_real_fit_span():
    snapshot, history = shape_projection("channel", length=240)
    before = deepcopy((snapshot, history))
    report = audit_structure(snapshot, history)
    assert (snapshot, history) == before
    assert report["legacy"] == classic_frame(snapshot, history).model_dump(mode="json")
    assert [w["requested_bars"] for w in report["windows"]] == list(WINDOWS)
    assert report["windows"][-1]["available_bars"] == 240
    assert all(w["candidate_count"] <= 32 for w in report["windows"])
    models = [m for w in report["windows"] for m in w["models"]]
    assert models
    assert any(m["fit_span_bars"] < 240 for m in models)
    assert all(
        isinstance(point["price"], str)
        for model in models
        for line in model["lines"]
        for point in line["points"]
    )
    assert report == audit_structure(snapshot, history)


@pytest.mark.parametrize("field", ["close", "clock", "source"])
def test_corrupt_identity_never_produces_a_report(field):
    snapshot, history = shape_projection("channel", length=240)
    if field == "close":
        history = history.model_copy(
            update={
                "candles": (
                    *history.candles[:-1],
                    history.candles[-1].model_copy(update={"close": 1}),
                )
            }
        )
    elif field == "clock":
        history = history.model_copy(update={"candles": history.candles[:-1]})
    else:
        history = history.model_copy(update={"source_url": "https://example.invalid/changed"})
    with pytest.raises(ValueError, match="identity_invalid"):
        audit_structure(snapshot, history)


def test_explicit_file_read_verifies_document_hash_and_cli_does_not_overwrite(tmp_path):
    snapshot, history = shape_projection("channel", length=240)
    documents = ResearchDocumentStore(
        tmp_path / "documents", max_storage_bytes=10_000_000, min_free_bytes=0
    )
    content = history.model_dump_json(exclude={"received_at"}).encode()
    identity = documents.put(content)
    snapshot = snapshot.model_copy(update={"history_document": identity})
    source = tmp_path / "snapshot.json"
    source.write_text(snapshot.model_dump_json(), encoding="utf-8")
    original = hashlib.sha256(source.read_bytes()).hexdigest()
    assert read_audit(source, documents.root)["input_hash"] == snapshot.analysis.input_hash
    with pytest.raises(FileExistsError):
        main(
            [
                "--snapshot",
                str(source),
                "--document-root",
                str(documents.root),
                "--output",
                str(source),
            ]
        )
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original
    path = documents.root / identity[:2] / f"{identity}.json.gz"
    path.write_bytes(b"broken")
    with pytest.raises(ValueError, match="missing_or_corrupt"):
        read_audit(source, documents.root)
