"""Exact bounded documents; archived implementation text is data, never executed."""

import hashlib
import importlib
import json
import sys
from pathlib import Path

from app.repositories.research_documents import MAX_DOCUMENT_BYTES
from app.schemas.research_diagnostic import DiagnosticBatch, DiagnosticReport
from app.schemas.research_diagnostic_execution import DiagnosticCandidateSummary
from app.services.research_diagnostic_metrics import diagnostic_metrics
from app.services.research_diagnostic_registry import DiagnosticRegistryError

MAX_RUN_BYTES = 1024 * 1024 * 1024
METHOD_MODULES = (
    "app.schemas.research",
    "app.schemas.research_diagnostic",
    "app.schemas.research_momentum",
    "app.schemas.research_price",
    "app.schemas.research_opportunity",
    "app.schemas.research_opportunity_experiment",
    "app.schemas.research_strategy_contract",
    "app.schemas.research_strategy_aggregate",
    "app.schemas.research_strategy_liquid",
    "app.services.research_price",
    "app.services.research_compression",
    "app.services.research_diagnostic_engine",
    "app.services.research_diagnostic_features",
    "app.services.research_diagnostic_outcomes",
    "app.services.research_diagnostic_excursions",
    "app.services.research_diagnostic_metrics",
    "app.services.research_strategy_geometry",
    "app.services.research_strategy_path",
    "app.services.research_strategy_levels",
    "app.services.research_diagnostic_artifacts",
    "app.schemas.research_diagnostic_execution",
    "app.services.research_diagnostic_execution",
    "app.services.research_diagnostic_sources",
    "app.services.research_diagnostic_registry",
    "app.services.research_technical",
)


def require_binding(value, attempt):
    if (
        any(
            getattr(value, field) != getattr(attempt, field)
            for field in (
                "execution_id",
                "registration_id",
                "tenant_id",
                "source_cutoff",
                "protocol_hash",
                "input_manifest_hash",
                "implementation_document",
            )
        )
        or value.recorded_at < attempt.recorded_at
    ):
        raise DiagnosticRegistryError("diagnostic_result_publication_binding_invalid", 503)


def document_body(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("diagnostic_document_duplicate_key")
        result[key] = value
    return result


def methodology_body():
    sources = []
    for name in METHOD_MODULES:
        module = importlib.import_module(name)
        path = Path(module.__file__)
        if path.suffix != ".py":
            raise ValueError("diagnostic_methodology_source_unavailable")
        body = path.read_bytes()
        sources.append(
            dict(module=name, sha256=hashlib.sha256(body).hexdigest(), utf8=body.decode("utf-8"))
        )
    return document_body(
        dict(
            version="diagnostic-methodology-source-bundle-v1",
            replay_policy="current_implementation_match_required_no_archived_code_execution",
            python_version=list(sys.version_info[:3]),
            selected_shared_modules=sources,
        )
    )


def archive_methodology(documents):
    body = methodology_body()
    return documents.put(body), len(body)


def require_current_methodology(documents, digest):
    if documents.get(digest) != methodology_body():
        raise ValueError("diagnostic_methodology_changed_requires_new_execution")


def read_model(documents, digest, schema):
    body = documents.get(digest)
    return schema.model_validate(json.loads(body, object_pairs_hook=unique_object)), len(body)


def bounded_batch(engine, offset):
    batch = engine.batch(offset=offset, limit=64)
    while True:
        body = document_body(batch)
        if len(body) <= MAX_DOCUMENT_BYTES:
            return batch, body
        count = len(batch.candidates) // 2
        if not count:
            raise ValueError("diagnostic_single_candidate_document_exceeds_budget")
        end = batch.offset + count
        batch = DiagnosticBatch(
            protocol_hash=batch.protocol_hash,
            dataset_hash=batch.dataset_hash,
            evaluated_at=batch.evaluated_at,
            offset=batch.offset,
            total_candidates=batch.total_candidates,
            next_offset=end if end < batch.total_candidates else None,
            candidates=batch.candidates[:count],
        )


def verified_report(engine, receipts, documents, attempt):
    """Read all stored batches and recompute every candidate from a fresh engine."""

    def batches():
        offset = 0
        for receipt in receipts:
            if (
                receipt.execution_id != attempt.execution_id
                or receipt.registration_id != attempt.registration_id
                or receipt.tenant_id != attempt.tenant_id
                or receipt.source_cutoff != attempt.source_cutoff
                or receipt.protocol_hash != attempt.protocol_hash
                or receipt.input_manifest_hash != attempt.input_manifest_hash
                or receipt.implementation_document != attempt.implementation_document
                or receipt.dataset_hash != engine.dataset_hash
                or receipt.total_candidates != engine.total
                or receipt.offset != offset
            ):
                raise ValueError("diagnostic_published_batch_binding_or_inventory_invalid")
            actual, size = read_model(documents, receipt.candidate_document, DiagnosticBatch)
            if size != receipt.document_bytes:
                raise ValueError("diagnostic_published_batch_byte_count_changed")
            rebuilt = engine.batch(offset=offset, limit=receipt.candidate_count)
            if actual != rebuilt or len(actual.candidates) != receipt.candidate_count:
                raise ValueError("diagnostic_published_candidate_reconstruction_mismatch")
            offset += receipt.candidate_count
            yield rebuilt
        if offset != engine.total:
            raise ValueError("diagnostic_published_inventory_incomplete")

    report = diagnostic_metrics(
        engine.protocol, batches(), dataset_hash=engine.dataset_hash, evaluated_at=engine.at
    )
    if report.grid_candidates != report.received_candidates:
        raise ValueError("diagnostic_published_inventory_incomplete")
    return report


def summary(candidate):
    raw = candidate.model_dump()
    raw["arms"] = [
        arm.model_dump(exclude={"events", "actual_pnl_evaluation", "execution_authority"})
        for arm in candidate.arms
    ]
    return DiagnosticCandidateSummary.model_validate(raw)


def read_report(documents, receipt):
    value, size = read_model(documents, receipt.report_document, DiagnosticReport)
    if (
        size != receipt.document_bytes
        or value.protocol_hash != receipt.protocol_hash
        or value.dataset_hash != receipt.dataset_hash
        or value.evaluated_at != receipt.source_cutoff
        or value.grid_candidates != value.received_candidates
        or value.grid_candidates != receipt.total_candidates
    ):
        raise ValueError("diagnostic_published_report_binding_invalid")
    return value
