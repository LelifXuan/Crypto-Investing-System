"""Rebuildable local artifacts over read-only publications, not formal registrations.

The CLI owns a new output directory. It never modifies the input database or
archive, and writes the completion manifest last. Verification independently
rebuilds every candidate/path from those same verified price publications.
"""

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.db import DatabaseManager
from app.repositories.research_documents import ResearchDocumentStore
from app.schemas.research_diagnostic import (
    DiagnosticBatch,
    DiagnosticInputReceipt,
    DiagnosticLocalManifest,
    DiagnosticReport,
    DiagnosticRequest,
)
from app.services.research_diagnostic_engine import DiagnosticEngine
from app.services.research_diagnostic_metrics import diagnostic_metrics
from app.services.research_diagnostic_sources import load_diagnostic_sources
from app.services.research_publication import ResearchPublicationService
from app.services.research_strategy_levels import _digest

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_RUN_BYTES = 1024 * 1024 * 1024


@asynccontextmanager
async def readonly_diagnostic_publications(database_path, documents_path):
    database_path = Path(database_path).resolve(strict=True)
    documents_path = Path(documents_path).resolve(strict=True)
    if not database_path.is_file() or not documents_path.is_dir():
        raise ValueError("diagnostic_source_paths_invalid")
    # SQLite enforces read-only mode, including if a future caller accidentally
    # uses a writer method. Never run DatabaseManager.connect/schema migration.
    url = URL.create(
        "sqlite+aiosqlite",
        database=database_path.as_uri(),
        query={"mode": "ro", "uri": "true"},
    )
    engine = create_async_engine(url, poolclass=NullPool)
    database = DatabaseManager()
    database._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield ResearchPublicationService(database, ResearchDocumentStore(documents_path))
    finally:
        await engine.dispose()


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("diagnostic_artifact_duplicate_json_key")
        value[key] = item
    return value


def read_artifact(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("diagnostic_artifact_missing_unsafe_or_oversized")
    return json.loads(path.read_bytes(), object_pairs_hook=_unique_object)


def _body(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class _Output:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(exist_ok=False)
        self.files, self.size = {}, 0

    def write(self, name, value, *, listed=True):
        body = _body(value)
        if len(body) > MAX_FILE_BYTES or self.size + len(body) > MAX_RUN_BYTES:
            raise ValueError("diagnostic_artifact_storage_budget_exceeded")
        with (self.root / name).open("xb") as stream:
            stream.write(body)
        self.size += len(body)
        if listed:
            self.files[name] = hashlib.sha256(body).hexdigest()


def _engine(request, inputs, at):
    return DiagnosticEngine(
        request.protocol,
        inputs.sources,
        evaluated_at=at,
        source_errors=inputs.errors,
        source_references=inputs.references,
    )


def _write_run(request, inputs, output, at, batch_limit):
    engine = _engine(request, inputs, at)
    output.write("request.json", request)
    output.write("inputs.json", [value.model_dump(mode="json") for value in inputs.receipts])

    def batches():
        offset = index = 0
        while True:
            batch = engine.batch(offset=offset, limit=batch_limit)
            output.write(f"batch-{index:06d}.json", batch)
            yield batch
            if batch.next_offset is None:
                break
            offset, index = batch.next_offset, index + 1

    report = diagnostic_metrics(
        request.protocol, batches(), dataset_hash=engine.dataset_hash, evaluated_at=at
    )
    output.write("report.json", report)
    manifest = DiagnosticLocalManifest(
        request_id=request.request_id,
        request_hash=_digest(request),
        protocol_hash=engine.protocol_hash,
        dataset_hash=engine.dataset_hash,
        evaluated_at=at,
        generated_at=datetime.now(timezone.utc),
        grid_candidates=engine.total,
        batch_limit=batch_limit,
        files=output.files,
    )
    output.write("manifest.json", manifest, listed=False)
    return manifest, report


async def write_diagnostic_run(publications, request, output_path, *, evaluated_at, batch_limit=64):
    request = DiagnosticRequest.model_validate(request)
    if type(batch_limit) is not int or not 1 <= batch_limit <= 128:
        raise ValueError("diagnostic_batch_limit_outside_1_128")
    output = _Output(output_path)
    inputs = await load_diagnostic_sources(publications, request.sources, as_of=evaluated_at)
    return await asyncio.to_thread(_write_run, request, inputs, output, evaluated_at, batch_limit)


def _read_local_run(output_path):
    root = Path(output_path)
    manifest = DiagnosticLocalManifest.model_validate(read_artifact(root / "manifest.json"))
    size = 0
    for name, digest in manifest.files.items():
        path = root / name
        read_artifact(path)
        body = path.read_bytes()
        size += len(body)
        if hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("diagnostic_artifact_hash_mismatch")
        if size > MAX_RUN_BYTES:
            raise ValueError("diagnostic_artifact_storage_budget_exceeded")
    request = DiagnosticRequest.model_validate(read_artifact(root / "request.json"))
    if (request.request_id, _digest(request), _digest(request.protocol)) != (
        manifest.request_id,
        manifest.request_hash,
        manifest.protocol_hash,
    ):
        raise ValueError("diagnostic_artifact_request_identity_mismatch")
    receipts = tuple(
        DiagnosticInputReceipt.model_validate(value)
        for value in read_artifact(root / "inputs.json")
    )
    report = DiagnosticReport.model_validate(read_artifact(root / "report.json"))
    return root, manifest, request, receipts, report


def _verify_run(root, manifest, request, inputs, report):
    engine = _engine(request, inputs, manifest.evaluated_at)
    if (engine.dataset_hash, engine.total) != (manifest.dataset_hash, manifest.grid_candidates):
        raise ValueError("diagnostic_artifact_dataset_identity_mismatch")
    names = sorted(name for name in manifest.files if name.startswith("batch-"))
    expected_names = []

    def batches():
        offset = index = 0
        while True:
            name = f"batch-{index:06d}.json"
            expected_names.append(name)
            if name not in manifest.files:
                raise ValueError("diagnostic_artifact_candidate_batch_missing")
            actual = DiagnosticBatch.model_validate(read_artifact(root / name))
            rebuilt = engine.batch(offset=offset, limit=manifest.batch_limit)
            if actual != rebuilt:
                raise ValueError("diagnostic_artifact_candidate_reconstruction_mismatch")
            yield rebuilt
            if rebuilt.next_offset is None:
                break
            offset, index = rebuilt.next_offset, index + 1

    rebuilt_report = diagnostic_metrics(
        request.protocol,
        batches(),
        dataset_hash=engine.dataset_hash,
        evaluated_at=manifest.evaluated_at,
    )
    if names != expected_names or report != rebuilt_report:
        raise ValueError("diagnostic_artifact_report_reconstruction_mismatch")
    return manifest, rebuilt_report


async def verify_diagnostic_run(publications, output_path):
    root, manifest, request, receipts, report = await asyncio.to_thread(
        _read_local_run, output_path
    )
    inputs = await load_diagnostic_sources(
        publications, request.sources, as_of=manifest.evaluated_at
    )
    if receipts != inputs.receipts:
        raise ValueError("diagnostic_artifact_source_receipts_changed")
    return await asyncio.to_thread(_verify_run, root, manifest, request, inputs, report)
