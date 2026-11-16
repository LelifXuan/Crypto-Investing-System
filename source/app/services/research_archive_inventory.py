"""Audit immutable and cached references without writes, DDL or automatic pruning."""

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.integrations.registered_fomc_parser import registered_policy_fact
from app.repositories.research_archive_lock import archive_files
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_structure_archive import StructureArchiveStore
from app.repositories.research_swing_checkpoints import SwingCheckpointStore
from app.schemas.research import EvidenceFact, ResearchSupplySchedule
from app.schemas.research_archive import ArchiveIssue, ArchiveObject, ResearchArchiveInventory
from app.schemas.research_compression_episode import ResearchCompressionEpisode
from app.schemas.research_diagnostic_execution import (
    DiagnosticBatchReceipt,
    DiagnosticExecutionAttempt,
    DiagnosticExecutionTerminal,
    DiagnosticReportReceipt,
)
from app.schemas.research_diagnostic_registry import DiagnosticRegistration
from app.schemas.research_eth_staking import StakingAttempt
from app.schemas.research_eth_withdrawals import WithdrawalAttempt
from app.schemas.research_experiment_catalog import (
    ExperimentCatalogEntry,
    ExperimentCatalogSyncReceipt,
)
from app.schemas.research_experiment_opportunity import ExperimentOpportunityRecord
from app.schemas.research_experiment_report import ExperimentReportRecord
from app.schemas.research_experiment_results import ExperimentEvaluationRecord
from app.schemas.research_fomc import (
    RegisteredFomcImport,
    RegisteredFomcPacket,
    RegisteredFomcRelease,
)
from app.schemas.research_macro import VendorForecast
from app.schemas.research_macro_expectations import CuratedMacroExpectation
from app.schemas.research_macro_import import MacroReleaseReceipt
from app.schemas.research_plan import ResearchPlanRevision
from app.schemas.research_price import ResearchPriceSnapshot
from app.schemas.research_reading import ReadingReceipt
from app.schemas.research_strategy import ResearchStrategyRevision
from app.schemas.research_strategy_experiment import ExperimentRecord
from app.schemas.research_structure_publication import StructureArchiveRoot
from app.schemas.research_swing_checkpoint import SwingCheckpointRoot
from app.schemas.research_swing_publication import (
    SwingHeadTransition,
    SwingPublication,
    SwingPublicationAttempt,
    validate_swing_checkpoint,
)
from app.services.research_reading_rules import validate_artifact
from app.services.research_structure_archive import (
    load_structure_archive,
    validate_structure_archive,
)
from app.services.research_supply_schedule import BUILTIN_HYPE_SCHEDULE
from app.services.research_swing_continuation import load_swing_checkpoint

INLINE_EVENTS = {"research.local_price_archive.v1", "research.local_price_archive_chunk.v1"}
EVENT_SCHEMAS = {
    "macro.fomc.release.v1": RegisteredFomcRelease,
    "macro.fomc.import.v1": RegisteredFomcImport,
    "research.evidence.v1": EvidenceFact,
    "research.price_snapshot.v1": ResearchPriceSnapshot,
    "research.plan_revision.v1": ResearchPlanRevision,
    "research.strategy_revision.v1": ResearchStrategyRevision,
    "research.experiment_registration.v1": ExperimentRecord,
    "research.experiment_registration.v2": ExperimentRecord,
    "research.diagnostic_registration.v1": DiagnosticRegistration,
    "research.diagnostic_execution.v1": DiagnosticExecutionAttempt,
    "research.diagnostic_batch.v1": DiagnosticBatchReceipt,
    "research.diagnostic_report.v1": DiagnosticReportReceipt,
    "research.diagnostic_execution_terminal.v1": DiagnosticExecutionTerminal,
    "research.experiment_opportunity.v1": ExperimentOpportunityRecord,
    "research.experiment_evaluation.v1": ExperimentEvaluationRecord,
    "research.experiment_report.v1": ExperimentReportRecord,
    "research.experiment_catalog.v1": ExperimentCatalogEntry,
    "research.experiment_catalog_sync.v1": ExperimentCatalogSyncReceipt,
    "research.supply_schedule.v1": ResearchSupplySchedule,
    "research.source_attempt.v1": None,
    "research.reading_capture.v1": ReadingReceipt,
    "research.macro_forecast.v1": VendorForecast,
    "research.macro_expectation.v1": CuratedMacroExpectation,
    "research.compression_episode.v1": ResearchCompressionEpisode,
    "research.swing_publication.v1": SwingPublication,
    "research.swing_head.v1": SwingHeadTransition,
    "research.swing_attempt.v1": SwingPublicationAttempt,
}
DOCUMENT_KEYS = {
    "document_sha256",
    "previous_document_sha256",
    "packet_sha256",
    "migration_source_document_sha256",
    "implementation_document",
    "candidate_document",
    "report_document",
    "history_document",
    "source_document_sha256",
    "body_sha256",
    "input_document",
    "raw_response_sha256",
    "parsed_row_sha256",
    "reading_document",
    "current_history_document",
    "participation_body_sha256",
    "participation_request_sha256",
    "catalog_document_sha256",
    "source_document",
    "instrument_source_document",
}
DOCUMENT_LISTS = {"raw_document_hashes", "archive_document_hashes"}
DOCUMENT_MAPS = {"source_response_sha256": {"spot", "swap", "oi"}}
EVENT_KEYS = {
    "execution_id",
    "previous_execution_id",
    "expected_execution_id",
    "batch_id",
    "terminal_id",
    "reading_id",
    "episode_id",
    "current_snapshot_id",
    "snapshot_id",
    "price_snapshot_id",
    "primary_snapshot_id",
    "parent_snapshot_id",
    "previous_snapshot_id",
    "fact_id",
    "attempt_id",
    "source_attempt_id",
    "publication_attempt_id",
    "forecast_id",
    "change_attempt_id",
    "previous_revision_id",
    "registration_id",
    "previous_registration_id",
    "expected_registration_id",
    "opportunity_id",
    "previous_opportunity_id",
    "revision_id",
    "evaluation_snapshot_id",
    "evaluation_id",
    "previous_evaluation_id",
    "expected_evaluation_id",
    "report_id",
    "previous_report_id",
    "inventory_snapshot_opportunity_id",
    "catalog_id",
    "previous_catalog_id",
}
EVENT_LISTS = {
    "batch_ids",
    "catalog_ids",
    "registration_ids",
    "revision_ids",
    "participation_attempt_ids",
    "participation_witness_fact_ids",
    "compression_snapshot_ids",
    "compression_episode_ids",
    "divergence_snapshot_ids",
    "divergence_attempt_ids",
    "macro_price_snapshot_ids",
    "macro_fact_ids",
    "macro_forecast_ids",
    "macro_release_import_ids",
    "macro_source_attempt_ids",
    "release_import_ids",
    "alternative_forecast_ids",
    "price_snapshot_ids",
    "context_snapshot_ids",
    "context_attempt_ids",
    "context_fact_ids",
    "context_forecast_ids",
    "fact_ids",
    "sample_fact_ids",
    "forecast_ids",
}
HASH = re.compile(r"[0-9a-f]{64}")


def inventory_archive(database: Path, documents: Path, *, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("archive_inventory_requires_utc_clock")
    now = now.astimezone(timezone.utc)
    references, event_references = defaultdict(set), defaultdict(set)
    issues = []
    roots = 0
    reading_receipts = []

    def issue(root, code):
        issues.append(ArchiveIssue(root_id=root, code=code))

    def document(value, root):
        if not isinstance(value, str) or not HASH.fullmatch(value):
            issue(root, "invalid_document_reference")
        else:
            references[value].add(root)

    def swing_root(value, root, schema, event_id, storage_version):
        # Explicit typed dispatch avoids treating swing content IDs, chain
        # hashes and numerical fingerprints as event/document foreign keys.
        item = schema.model_validate(value)
        identity = (
            item.snapshot_id
            if schema is SwingPublication
            else (item.head_id if schema is SwingHeadTransition else item.attempt_id)
        )
        if storage_version != 1 or identity != event_id:
            raise ValueError("swing_archive_event_identity_invalid")
        for name in (
            ("price_snapshot_id", "previous_snapshot_id")
            if schema is SwingPublication
            else ("snapshot_id", "price_snapshot_id", "previous_head_id", "source_attempt_id")
            if schema is SwingHeadTransition
            else ("price_snapshot_id", "snapshot_id")
        ):
            identity = getattr(item, name, None)
            if identity:
                event_references[identity].add(f"{root}.{name}")
        if schema is not SwingPublication:
            return
        document(item.history_document, root + ".history_document")
        document(item.checkpoint_document, root + ".checkpoint_document")
        checkpoint_store = ResearchDocumentStore(documents, max_storage_bytes=0, min_free_bytes=0)
        try:
            checkpoint_root = SwingCheckpointRoot.model_validate_json(
                checkpoint_store.get(item.checkpoint_document)
            )
            arrays = [
                (f"layers[{i}].anchors", layer.anchors)
                for i, layer in enumerate(checkpoint_root.layers)
            ]
            arrays.extend(
                (key, getattr(checkpoint_root, key))
                for key in ("transitions", "ambiguous_bars", "bar_hashes")
            )
            for key, array in arrays:
                for index, digest in enumerate(array.documents):
                    document(digest, f"{root}.checkpoint.{key}.documents[{index}]")
            state = load_swing_checkpoint(
                SwingCheckpointStore(checkpoint_store), item.checkpoint_document
            )
            validate_swing_checkpoint(item, state)
            if item.structure is not None:
                packet = item.structure
                document(packet.archive_document, root + ".structure.archive_document")
                structure_root = StructureArchiveRoot.model_validate_json(
                    checkpoint_store.get(packet.archive_document)
                )
                document(
                    structure_root.checkpoint_document, root + ".structure.checkpoint_document"
                )
                for kind, array in structure_root.arrays.items():
                    for index, digest in enumerate(array.documents):
                        document(digest, f"{root}.structure.{kind}.documents[{index}]")
                if structure_root.checkpoint_document != item.checkpoint_document:
                    raise ValueError("structure_archive_checkpoint_binding_invalid")
                lifecycle, envelope = load_structure_archive(
                    StructureArchiveStore(checkpoint_store), packet.archive_document
                )
                validate_structure_archive(item, lifecycle, envelope)
        except (ValueError, OSError, TypeError):
            issue(root, "swing_checkpoint_invalid_or_unavailable")

    def walk(
        value,
        root,
        hash_identifiers=frozenset(),
        optional_lookups=frozenset(),
        document_sizes=frozenset(),
    ):
        if isinstance(value, list):
            for i, child in enumerate(value):
                walk(child, f"{root}[{i}]", hash_identifiers, optional_lookups, document_sizes)
        elif isinstance(value, dict):
            for key, child in value.items():
                path = f"{root}.{key}"
                if child is None:
                    continue
                if path in document_sizes:
                    # Only the typed batch/report root may describe its
                    # uncompressed byte count; never exempt arbitrary fields.
                    if type(child) is not int or not 0 < child <= 16 * 1024 * 1024:
                        issue(path, "invalid_document_byte_count")
                elif path in optional_lookups:
                    # A frozen unavailable selection is a lookup identity, not
                    # a claim that a publication existed. Only these validated
                    # receipt/request positions may lack the selected event.
                    if not isinstance(child, str) or not re.fullmatch(
                        r"research-price:[0-9a-f]{64}", child
                    ):
                        issue(path, "invalid_optional_price_lookup")
                elif path in hash_identifiers:
                    if not isinstance(child, str) or not HASH.fullmatch(child):
                        issue(path, "invalid_hash_identifier")
                elif key in DOCUMENT_KEYS:
                    document(child, path)
                elif key in DOCUMENT_LISTS:
                    if not isinstance(child, list):
                        issue(path, "invalid_document_reference_list")
                    else:
                        for item in child:
                            document(item, path)
                elif key in DOCUMENT_MAPS:
                    # CoinGlass flow retains one complete response per source.
                    # These are archive references, not ignorable hash labels.
                    if not isinstance(child, dict) or not child:
                        issue(path, "invalid_document_reference_map")
                    else:
                        for source, digest in child.items():
                            if source not in DOCUMENT_MAPS[key]:
                                issue(path, "invalid_document_reference_map")
                            document(digest, f"{path}.{source}")
                elif key in EVENT_KEYS or key in EVENT_LISTS:
                    if key in EVENT_LISTS and not isinstance(child, list):
                        issue(path, "invalid_event_reference_list")
                        continue
                    values = child if key in EVENT_LISTS and isinstance(child, list) else [child]
                    for item in values:
                        if isinstance(item, str):
                            event_references[item].add(path)
                        else:
                            issue(path, "invalid_event_reference")
                elif ("document" in key.lower() or key.endswith("_sha256")) and key not in {
                    "documents",
                    "source_documents",
                }:
                    issue(path, "unknown_document_reference_field")
                else:
                    walk(child, path, hash_identifiers, optional_lookups, document_sizes)

    def parse(payload, root, schema, *, event_type=None, event_id=None, storage_version=None):
        nonlocal roots
        roots += 1
        try:

            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("duplicate_root_key")
                    result[key] = value
                return result

            value = json.loads(payload, object_pairs_hook=unique)
            if not isinstance(value, dict):
                raise ValueError("invalid_root_object")
            if schema in (SwingPublication, SwingHeadTransition, SwingPublicationAttempt):
                swing_root(value, root, schema, event_id, storage_version)
                return
            identifiers = (
                {f"{root}.episode.episode_id"}
                if schema is ExperimentOpportunityRecord
                else frozenset()
            )
            if schema is ExperimentEvaluationRecord and isinstance(value.get("rows"), list):
                # Result episode IDs are content identities, while compression
                # episode IDs elsewhere remain event foreign keys. Never exempt
                # arbitrary nested episode_id fields from reference protection.
                identifiers = {f"{root}.rows[{i}].episode_id" for i in range(len(value["rows"]))}
            optional_lookups = set()
            if schema is DiagnosticRegistration:
                diagnostic = DiagnosticRegistration.model_validate(value)
                for index, receipt in enumerate(diagnostic.inputs.receipts):
                    if receipt.status == "unavailable":
                        optional_lookups.update(
                            {
                                f"{root}.request.sources[{index}].snapshot_id",
                                f"{root}.inputs.receipts[{index}].selection.snapshot_id",
                            }
                        )
            document_sizes = (
                {f"{root}.document_bytes"}
                if schema in (DiagnosticBatchReceipt, DiagnosticReportReceipt)
                else frozenset()
            )
            walk(value, root, identifiers, optional_lookups, document_sizes)
            if isinstance(value.get("schema_version"), str) and value["schema_version"].startswith(
                "eth-staking-source-attempt-"
            ):
                StakingAttempt.model_validate(value)
            if isinstance(value.get("schema_version"), str) and value["schema_version"].startswith(
                "eth-withdrawal-source-attempt-"
            ):
                WithdrawalAttempt.model_validate(value)
            if value.get("schema_version") == "research-macro-release-import-v1":
                MacroReleaseReceipt.model_validate(value)
            if schema:
                schema.model_validate(value)
            if schema is ExperimentRecord and event_type is not None:
                expected = "research-experiment-registration-v" + event_type.rsplit(".v", 1)[1]
                if value.get("version") != expected or value.get("registration_id") != event_id:
                    raise ValueError("experiment_archive_version_or_identity_invalid")
            if schema is ExperimentOpportunityRecord and value.get("opportunity_id") != event_id:
                raise ValueError("experiment_opportunity_archive_identity_invalid")
            for record_schema, identity_field in (
                (DiagnosticExecutionAttempt, "execution_id"),
                (DiagnosticBatchReceipt, "batch_id"),
                (DiagnosticReportReceipt, "report_id"),
                (DiagnosticExecutionTerminal, "terminal_id"),
                (DiagnosticRegistration, "registration_id"),
                (ExperimentCatalogEntry, "catalog_id"),
                (ExperimentCatalogSyncReceipt, "sync_id"),
                (ExperimentEvaluationRecord, "evaluation_id"),
                (ExperimentReportRecord, "report_id"),
            ):
                if schema is record_schema and (
                    value.get(identity_field) != event_id or storage_version != 1
                ):
                    raise ValueError("experiment_result_archive_identity_or_version_invalid")
            if schema is ReadingReceipt:
                reading_receipts.append(ReadingReceipt.model_validate(value))
            if schema in (RegisteredFomcRelease, RegisteredFomcImport):
                if storage_version != 1:
                    raise ValueError("fomc_archive_storage_version_invalid")
            if schema is RegisteredFomcRelease and value.get("fact_id") != event_id:
                raise ValueError("fomc_archive_identity_invalid")
            if schema is RegisteredFomcImport:
                try:
                    packet_store = ResearchDocumentStore(
                        documents, max_storage_bytes=0, min_free_bytes=0
                    )
                    packet = RegisteredFomcPacket.model_validate(
                        json.loads(
                            packet_store.get(value["packet_sha256"]), object_pairs_hook=unique
                        )
                    )
                    document(
                        packet.migration_source_document_sha256,
                        root + ".packet.migration_source_document_sha256",
                    )
                    for index, item in enumerate(packet.documents):
                        original, _ = registered_policy_fact(
                            item.html,
                            dict(url=item.source_url, published_at=item.published_at),
                            received_at=item.received_at,
                        )
                        if (
                            original.values != {"lower": item.lower, "upper": item.upper}
                            or original.metadata["action"] != item.action
                        ):
                            raise ValueError("fomc_packet_original_mismatch")
                        document(
                            hashlib.sha256(item.html.encode()).hexdigest(),
                            root + f".packet.documents[{index}]",
                        )
                except OSError:
                    issue(root, "fomc_import_packet_unavailable")

        except (ValueError, TypeError):
            issue(root, "invalid_reference_root")

    # mode=ro + query_only prevents schema adoption, migration and fact writes.
    # Connection.__exit__ only ends a transaction; it does not close SQLite.
    # Deterministic close also releases Windows file handles before temp cleanup.
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        counts = dict(
            connection.execute(
                "SELECT event_type,count(*) FROM event_store "
                "WHERE (event_type LIKE 'research.%' OR event_type LIKE 'macro.fomc.%') "
                "GROUP BY event_type"
            )
        )
        for event_type in sorted(set(counts) - set(EVENT_SCHEMAS) - INLINE_EVENTS):
            issue(event_type, "unknown_research_event_type")
        excluded = sum(counts.get(name, 0) for name in INLINE_EVENTS)
        # Old three-column diagnostic fixtures remain readable. New result
        # events require their storage version and fail closed if it is absent.
        event_columns = {row[1] for row in connection.execute("PRAGMA table_info(event_store)")}
        storage_column = "schema_version" if "schema_version" in event_columns else "NULL"
        for identity, event_type, payload, storage_version in connection.execute(
            f"SELECT event_id,event_type,payload,{storage_column} FROM event_store "
            "WHERE (event_type LIKE 'research.%' OR event_type LIKE 'macro.fomc.%') "
            "AND event_type NOT IN (?,?)",
            tuple(sorted(INLINE_EVENTS)),
        ):
            parse(
                payload,
                f"event:{identity}",
                EVENT_SCHEMAS.get(event_type),
                event_type=event_type,
                event_id=identity,
                storage_version=storage_version,
            )
        has_heads = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='page_snapshot_cache'"
        ).fetchone()
        if has_heads:
            for key, payload, meta in connection.execute(
                "SELECT cache_key,payload_json,meta_json FROM page_snapshot_cache "
                "WHERE page_type='research_price' OR cache_key LIKE 'research-price-v1:%'"
            ):
                parse(payload, f"head:{key}", ResearchPriceSnapshot)
                parse(meta, f"head-meta:{key}", None)
        for identity, paths in event_references.items():
            if (
                connection.execute(
                    "SELECT 1 FROM event_store WHERE event_id=?", (identity,)
                ).fetchone()
                is None
            ):
                for path in sorted(paths):
                    issue(path, "missing_referenced_event")

    capture = BUILTIN_HYPE_SCHEDULE.source_document_sha256
    store = ResearchDocumentStore(documents, max_storage_bytes=0, min_free_bytes=0)
    for receipt in reading_receipts:
        try:
            validate_artifact(json.loads(store.get(receipt.reading_document)), receipt)
        except (ValueError, OSError, KeyError, TypeError):
            issue(receipt.reading_id, "reading_artifact_invalid")
    if store._path(capture).exists():
        references[capture].add("builtin:HYPE.source_document_sha256")
    optional_missing = not store._path(capture).exists()
    entries, present = [], set()
    total = 0
    try:
        for path, stat in archive_files(documents):
            total += stat.st_size
            relative = path.relative_to(documents).as_posix()
            digest = path.name.removesuffix(".json.gz")
            valid = HASH.fullmatch(digest) and path == store._path(digest)
            if valid:
                present.add(digest)
                try:
                    store.get(digest)
                except ValueError:
                    issue(relative, "archive_object_corrupt")
            elif not path.name.endswith(".pending"):
                issue(relative, "unrecognized_archive_file")
            old = datetime.fromtimestamp(stat.st_mtime, timezone.utc) <= now - timedelta(days=30)
            entries.append((relative, stat.st_size, digest if valid else None, old))
    except OSError:
        issue("archive", "archive_inventory_unreadable")
    for missing in sorted(set(references) - present):
        issue(missing, "referenced_archive_missing")
    objects = tuple(
        ArchiveObject(
            path=relative,
            compressed_bytes=size,
            sha256=digest,
            referenced_by=tuple(sorted(references.get(digest, ()))),
            status="protected"
            if digest in references
            else "blocked"
            if issues
            else "pending"
            if digest is None
            else "review_required"
            if old
            else "grace_period",
        )
        for relative, size, digest, old in sorted(entries)
    )
    return ResearchArchiveInventory(
        created_at=now,
        status="blocked" if issues else "ready",
        event_type_counts=counts,
        roots_scanned=roots,
        inline_archive_events_excluded=excluded,
        compressed_bytes=total,
        unique_referenced_objects=len(references),
        missing_optional_builtin_capture=optional_missing,
        objects=objects,
        issues=tuple(issues),
    )
