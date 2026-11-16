"""Root coverage and fail-closed review lists, with no database/file mutations."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone

import pytest
from test_research_plans import plans as plans
from test_research_publication import publisher as publisher

from app.db.models.market import PageSnapshotCache
from app.repositories.research_documents import ResearchDocumentStore
from app.services.research_archive_inventory import inventory_archive

NOW = datetime(2026, 10, 20, tzinfo=timezone.utc)


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "research.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE event_store(event_id TEXT PRIMARY KEY,event_type TEXT,payload TEXT)"
        )
    return path, ResearchDocumentStore(
        tmp_path / "documents", max_storage_bytes=100000, min_free_bytes=0
    )


def add(path, identity, payload, kind="research.source_attempt.v1"):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO event_store VALUES(?,?,?)", (identity, kind, json.dumps(payload))
        )


def old(store, digest):
    os.utime(store._path(digest), (1, 1))


def test_flow_response_map_protects_every_original_and_detects_missing_body(archive):
    path, store = archive
    digests = {key: store.put(key.encode()) for key in ("spot", "swap", "oi")}
    add(path, "flow-attempt", {"source_response_sha256": digests})
    result = inventory_archive(path, store.root, now=NOW)
    assert result.status == "ready"
    assert all(item.status == "protected" and item.referenced_by for item in result.objects)
    store._path(digests["spot"]).unlink()
    result = inventory_archive(path, store.root, now=NOW)
    assert result.status == "blocked"
    assert any(item.code == "referenced_archive_missing" for item in result.issues)


@pytest.mark.parametrize(
    "field",
    ["participation_body_sha256", "participation_request_sha256", "catalog_document_sha256"],
)
def test_independent_participation_references_are_protected_without_redundant_list(archive, field):
    path, store = archive
    digest = store.put(field.encode())
    old(store, digest)
    add(path, "participation-attempt", {field: digest})
    report = inventory_archive(path, store.root, now=NOW)
    assert not report.issues
    assert len(report.objects) == 1 and report.objects[0].status == "protected"
    store._path(digest).unlink()
    report = inventory_archive(path, store.root, now=NOW)
    assert any(i.code == "referenced_archive_missing" for i in report.issues)


@pytest.mark.parametrize("value", [[], {}, "bad", {"spot": "bad"}, {"unexpected": "a" * 64}])
def test_malformed_flow_response_map_blocks_inventory(archive, value):
    path, store = archive
    add(path, "flow-attempt", {"source_response_sha256": value})
    result = inventory_archive(path, store.root, now=NOW)
    assert result.status == "blocked"
    assert any(
        item.code in {"invalid_document_reference_map", "invalid_document_reference"}
        for item in result.issues
    )


@pytest.mark.parametrize("broken_schema", [False, True])
def test_read_only_connection_is_closed_on_success_and_error(archive, monkeypatch, broken_schema):
    path, store = archive
    original, connections = sqlite3.connect, []
    if broken_schema:
        with closing(original(path)) as connection, connection:
            connection.execute("DROP TABLE event_store")

    class Tracked(sqlite3.Connection):
        closed = False

        def close(self):
            self.closed = True
            return super().close()

    def connect(*args, **kwargs):
        connection = original(*args, **kwargs, factory=Tracked)
        connections.append(connection)  # Keep alive, so GC cannot make this pass.
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    if broken_schema:
        with pytest.raises(sqlite3.OperationalError):
            inventory_archive(path, store.root, now=NOW)
    else:
        assert inventory_archive(path, store.root, now=NOW).status == "ready"
    assert len(connections) == 1 and connections[0].closed
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_failed_attempts_all_document_fields_and_inline_exclusion_are_protected(archive):
    path, store = archive
    digests = [store.put(f"document-{i}".encode()) for i in range(9)]
    add(
        path,
        "failed",
        {
            "status": "source_unavailable",
            "raw_document_hashes": [digests[0]],
            "archive_document_hashes": [digests[1]],
            "input_document": digests[2],
            "documents": [{"body_sha256": digests[3]}],
            "source_documents": [{"body_sha256": digests[4]}],
            "frozen": {
                "facts": [{"metadata": {"parsed_row_sha256": digests[5]}}],
                "prices": [{"history_document": digests[6]}],
            },
            "raw_response_sha256": digests[7],
            "source_document_sha256": digests[8],
        },
    )
    add(
        path, "inline", "not an external document manifest", "research.local_price_archive_chunk.v1"
    )
    orphan = store.put(b"unreferenced byte object")
    for digest in [*digests, orphan]:
        old(store, digest)
    before = path.read_bytes()
    file_before = {
        file.relative_to(store.root).as_posix(): file.read_bytes()
        for file in store.root.rglob("*")
        if file.is_file()
    }
    result = inventory_archive(path, store.root, now=NOW)
    assert result.status == "ready" and result.inline_archive_events_excluded == 1
    assert result.unique_referenced_objects == 9
    assert sum(item.status == "protected" for item in result.objects) == 9
    assert (
        next(item for item in result.objects if item.sha256 == orphan).status == "review_required"
    )
    assert result.deletion_supported is False and result.missing_optional_builtin_capture
    assert path.read_bytes() == before
    assert {
        file.relative_to(store.root).as_posix(): file.read_bytes()
        for file in store.root.rglob("*")
        if file.is_file()
    } == file_before


@pytest.mark.parametrize(
    "failure",
    [
        "unknown_type",
        "unknown_field",
        "invalid_root",
        "missing_document",
        "missing_event",
        "corrupt",
    ],
)
def test_any_unknown_or_damaged_root_blocks_unreferenced_review_candidates(archive, failure):
    path, store = archive
    orphan = store.put(b"old unused")
    old(store, orphan)
    if failure == "unknown_type":
        add(path, "new", {}, "research.future.v99")
    elif failure == "unknown_field":
        add(path, "new", {"next_document_sha256": "a" * 64})
    elif failure == "invalid_root":
        add(path, "bad", {}, "research.evidence.v1")
    elif failure == "missing_document":
        add(path, "new", {"history_document": "a" * 64})
    elif failure == "missing_event":
        add(path, "new", {"fact_ids": ["missing-fact"]})
    else:
        store._path(orphan).write_bytes(b"damaged gzip")
    result = inventory_archive(path, store.root, now=NOW)
    assert result.status == "blocked" and result.issues
    assert not any(item.status == "review_required" for item in result.objects)
    assert store._path(orphan).exists()


async def test_real_plan_frozen_prices_and_cache_head_references_are_audited(plans, publisher):
    service, request = plans
    revision = await service.write(request, tenant_id="local", actor_id="tester")
    async with publisher.database.writer_session() as session:
        session.add(
            PageSnapshotCache(
                cache_key="research-price-v1:BTC:SPOT:4h",
                page_type="research_price",
                payload_json=revision.frozen.prices[0].model_dump(mode="json"),
                meta_json={},
            )
        )
    path = publisher.database._session_factory.kw["bind"].url.database
    from pathlib import Path

    result = inventory_archive(Path(path), publisher.documents.root, now=NOW)
    assert result.status == "ready", result.issues
    assert result.event_type_counts["research.plan_revision.v1"] == 1
    for price in revision.frozen.prices:
        item = next(item for item in result.objects if item.sha256 == price.history_document)
        assert item.status == "protected"
        assert any(revision.revision_id in root for root in item.referenced_by)
        assert any(price.snapshot_id in root for root in item.referenced_by)
    assert any(root.startswith("head:") for item in result.objects for root in item.referenced_by)


def test_cli_refuses_missing_database_without_creating_it(tmp_path):
    from pathlib import Path

    database = tmp_path / "missing.db"
    result = subprocess.run(
        [
            sys.executable,
            "scripts/audit_research_archive.py",
            "--database",
            str(database),
            "--documents",
            str(tmp_path / "documents"),
        ],
        cwd=Path(__file__).parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "blocked"
    assert not database.exists() and not (tmp_path / "documents").exists()
