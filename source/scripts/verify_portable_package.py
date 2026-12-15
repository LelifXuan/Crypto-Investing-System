"""Verify a built portable package without leaking secrets.

Checks (fail-closed):
1. the archive opens and PACKAGE-MANIFEST.json parses;
2. the archive contains a non-empty source/.env matching its manifest digest;
3. the secret gate scans every other file (credential-like filenames and
   non-placeholder sensitive assignments in config-surface files);
4. every member digest, safe extraction paths and shipped research reader match;
   start.bat, embedded runtime, app entry and PACKAGE-README exist;
5. optional ``--extract``: unpacks to a temp dir (try/verify/finally), checks
   the key files on disk, and ALWAYS cleans up. Cleanup failure is reported as
   ``sensitive_cleanup_status = "failed"`` instead of being swallowed.

Secret values are never printed. Output: one JSON result on stdout;
exit code 0 only when every check passed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

# Direct CLI execution puts scripts/, but not its sibling app/, on sys.path.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import migration_hash

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from build_private_portable import (  # noqa: E402
    PREFIX,
    _runtime_public_artifact,
    collect_secret_violations,
    credential_filename_violation,
)

REQUIRED_MEMBERS = (
    "start.bat",
    "source/app/main.py",
    "source/runtime_python/python.exe",
    "source/.env",
    "PACKAGE-README.md",
    "PACKAGE-MANIFEST.json",
)


def _strip_prefix(name: str) -> str:
    return name[len(PREFIX) :] if name.startswith(PREFIX) else name


def _declared_checksum(source_text: str) -> str:
    """源码里声明的 RESOURCE_SHA256；缺失或重复时返回空串（必然不匹配）。

    直接写 ``re.findall(...) != [digest]`` 比较的是**列表**，换成
    ``[digest] not in pair`` 会恒为真。这里显式取唯一值，语义才正确。
    """
    found = re.findall(r'^RESOURCE_SHA256 = "([a-f0-9]{64})"', source_text, flags=re.MULTILINE)
    return found[0] if len(found) == 1 else ""


def verify_integrity(archive: zipfile.ZipFile, manifest: dict) -> str | None:
    """Check the actual member set and every digest before extracting any bytes."""
    names = [item.filename for item in archive.infolist()]
    if len({name.casefold() for name in names}) != len(names):
        return "duplicate_archive_member"
    for item in archive.infolist():
        name = item.filename
        if (
            not name.startswith(PREFIX)
            or "\\" in name
            or ":" in name
            or ".." in PurePosixPath(name).parts
            or str(PurePosixPath(name)) != name.rstrip("/")
            or stat.S_ISLNK(item.external_attr >> 16)
        ):
            return "invalid_archive_member_path"
    expected = manifest.get("files")
    if not isinstance(expected, dict) or not expected:
        return "manifest_files_missing"
    if any(
        not isinstance(name, str)
        or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        for name, digest in expected.items()
    ):
        return "manifest_digest_invalid"
    actual = {item.filename for item in archive.infolist() if not item.is_dir()}
    if actual != {PREFIX + name for name in expected} | {PREFIX + "PACKAGE-MANIFEST.json"}:
        return "manifest_member_set_mismatch"
    for name, digest in expected.items():
        with archive.open(PREFIX + name) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return "manifest_file_digest_mismatch"
    research = manifest.get("research")
    if research is not None:
        if not isinstance(research, dict) or research.get("home_path") != "/research-page":
            return "research_entrypoint_invalid"
        reader = "source/app/static/pages/research/" + (
            "reading_v28.js"
            if research.get("reader_version") == "research-reading-v28"
            else "reading_v27.js"
            if research.get("reader_version") == "research-reading-v27"
            else "reading_v26.js"
            if research.get("reader_version") == "research-reading-v26"
            else "reading_v25.js"
            if research.get("reader_version") == "research-reading-v25"
            else "reading_v24.js"
            if research.get("reader_version") == "research-reading-v24"
            else "reading_v23.js"
            if research.get("reader_version") == "research-reading-v23"
            else "reading_v22.js"
            if research.get("reader_version") == "research-reading-v22"
            else "reading_v21.js"
            if research.get("reader_version") == "research-reading-v21"
            else "reading_v20.js"
            if research.get("reader_version") == "research-reading-v20"
            else "reading_v19.js"
            if research.get("reader_version") == "research-reading-v19"
            else "reading_v18.js"
            if research.get("reader_version") == "research-reading-v18"
            else "reasoning.js"
        )
        primary_resources = (
            {
                "source/app/static/pages/research/" + name
                for name in (
                    "primary_context.js",
                    "reasoning.js",
                    "model.js",
                    "observations.js",
                    "situation_inputs.js",
                    "situations.js",
                    "condition_transitions.js",
                    "situation_transitions.js",
                    "momentum.js",
                    "classic.js",
                    "indicator_context.js",
                )
            }
            if research.get("reader_version")
            in {
                "research-reading-v18",
                "research-reading-v19",
                "research-reading-v20",
                "research-reading-v21",
                "research-reading-v22",
                "research-reading-v23",
                "research-reading-v24",
                "research-reading-v25",
                "research-reading-v26",
                "research-reading-v27",
                "research-reading-v28",
            }
            else set()
        )
        if research.get("reader_version") in {
            "research-reading-v19",
            "research-reading-v20",
            "research-reading-v21",
            "research-reading-v22",
            "research-reading-v23",
            "research-reading-v24",
            "research-reading-v25",
            "research-reading-v26",
            "research-reading-v27",
            "research-reading-v28",
        }:
            primary_resources.update(
                "source/app/static/pages/research/" + name
                for name in ("reading_v18.js", "horizons.js")
            )
        if research.get("reader_version") in {
            "research-reading-v20",
            "research-reading-v21",
            "research-reading-v22",
            "research-reading-v23",
            "research-reading-v24",
            "research-reading-v25",
            "research-reading-v26",
            "research-reading-v27",
            "research-reading-v28",
        }:
            primary_resources.update(
                "source/app/static/pages/research/" + name
                for name in ("reading_v19.js", "model_context.js", "model_reads.js")
            )
        if research.get("reader_version") in {
            "research-reading-v21",
            "research-reading-v22",
            "research-reading-v23",
            "research-reading-v24",
            "research-reading-v25",
            "research-reading-v26",
            "research-reading-v27",
            "research-reading-v28",
        }:
            primary_resources.update(
                "source/app/static/pages/research/" + name
                for name in ("reading_v20.js", "macro_release_context.js", "macro_reads.js")
            )
        if research.get("reader_version") in {
            "research-reading-v22",
            "research-reading-v23",
            "research-reading-v24",
            "research-reading-v25",
            "research-reading-v26",
            "research-reading-v27",
            "research-reading-v28",
        }:
            primary_resources.update(
                "source/app/static/pages/research/" + name
                for name in ("reading_v21.js", "dynamic_horizons.js")
            )
        if research.get("reader_version") in {
            "research-reading-v23",
            "research-reading-v24",
            "research-reading-v25",
            "research-reading-v26",
            "research-reading-v27",
            "research-reading-v28",
        }:
            primary_resources.update(
                "source/app/static/pages/research/" + name
                for name in (
                    "reading_v22.js",
                    "divergence_context.js",
                    "divergence_reads.js",
                    "divergence_chart.js",
                )
            )
            primary_resources.update(
                "source/app/" + name
                for name in (
                    "schemas/research_divergence.py",
                    "schemas/research_divergence_reading.py",
                    "services/research_divergence.py",
                    "services/research_divergence_reader.py",
                    "services/research_divergence_capture.py",
                    "api/v1/endpoints/research_divergence.py",
                )
            )
        if research.get("reader_version") in {
            "research-reading-v24",
            "research-reading-v25",
            "research-reading-v26",
            "research-reading-v27",
            "research-reading-v28",
        }:
            primary_resources.update(
                "source/app/" + name
                for name in (
                    "static/pages/research/reading_v23.js",
                    "static/pages/research/evolution_context.js",
                    "static/pages/research/evolution_reads.js",
                    "static/ui/researchDivergence.js",
                    "schemas/research_weekly_contacts.py",
                    "schemas/research_divergence_changes.py",
                    "schemas/research_divergence_evolution.py",
                    "schemas/research_divergence_evolution_reading.py",
                    "schemas/research_reference_evolution.py",
                    "services/research_weekly_contacts.py",
                    "services/research_divergence_changes.py",
                    "services/research_divergence_evolution.py",
                    "services/research_divergence_evolution_capture.py",
                    "services/research_reference_evolution.py",
                    "services/research_capture_pool.py",
                    "api/v1/endpoints/research_divergence_evolution.py",
                    "api/v1/endpoints/research_reference.py",
                )
            )
        if research.get("reader_version") in {
            "research-reading-v25",
            "research-reading-v26",
            "research-reading-v27",
            "research-reading-v28",
        }:
            primary_resources.update(
                "source/app/" + name
                for name in (
                    "static/pages/research/reading_v24.js",
                    "static/pages/research/capture_v3.js",
                    "static/pages/research/compression_context.js",
                    "static/pages/research/compression_reads.js",
                    "static/pages/research/compression_actions.js",
                    "static/pages/research/compression_presentation.js",
                    "schemas/research_compression.py",
                    "schemas/research_compression_episode.py",
                    "schemas/research_compression_reading.py",
                    "services/research_compression.py",
                    "services/research_compression_reader.py",
                    "services/research_compression_episode.py",
                    "services/research_compression_episode_reader.py",
                    "services/research_compression_capture.py",
                    "services/research_capture_pool_v3.py",
                    "repositories/research_compression_episodes.py",
                    "api/v1/endpoints/research_compression.py",
                    "api/v1/endpoints/research_compression_episodes.py",
                )
            )
        if research.get("reader_version") in {
            "research-reading-v26",
            "research-reading-v27",
            "research-reading-v28",
        }:
            primary_resources.update(
                "source/app/" + name
                for name in (
                    "static/pages/research/reading_v25.js",
                    "static/pages/research/capture_v4.js",
                    "static/pages/research/participation_context.js",
                    "static/pages/research/participation_reads.js",
                    "static/pages/research/participation_presentation.js",
                    "static/pages/research/participation_chart.js",
                    "schemas/research_participation.py",
                    "schemas/research_participation_comparison.py",
                    "schemas/research_participation_reading.py",
                    "services/research_participation.py",
                    "services/research_participation_reader.py",
                    "services/research_participation_parser.py",
                    "services/research_participation_comparison.py",
                    "services/research_participation_comparison_reader.py",
                    "services/research_participation_capture.py",
                    "services/research_participation_publisher.py",
                    "services/research_capture_pool_v4.py",
                    "repositories/research_participation.py",
                    "api/v1/endpoints/research_participation.py",
                    "integrations/coinglass_participation.py",
                )
            )
        if research.get("reader_version") in {"research-reading-v27", "research-reading-v28"}:
            primary_resources.update(
                "source/app/" + name
                for name in (
                    "static/pages/research/reading_v26.js",
                    "static/pages/research/capture_v5.js",
                    "static/pages/research/fomc_history.js",
                    "static/pages/research/fomc_reads.js",
                    "static/pages/research/fomc_presentation.js",
                    "integrations/registered_fomc_parser.py",
                    "schemas/research_fomc.py",
                    "schemas/research_fomc_context.py",
                    "schemas/research_fomc_reading.py",
                    "services/research_fomc_reader.py",
                    "services/research_fomc_context.py",
                    "services/research_fomc_reading.py",
                    "services/research_fomc_capture.py",
                    "services/research_capture_pool_v5.py",
                )
            )
        required = {
            reader,
            "source/app/static/pages/research.js",
            "source/app/static/research.css",
        } | primary_resources
        if research.get("whole_explanation_replay") is True:
            required.update(
                {
                    "source/app/static/pages/research/readings.js",
                    "source/app/static/pages/research/reading_replay.js",
                    "source/app/services/research_readings.py",
                    "source/app/services/research_reading_rules.py",
                    "source/app/services/research_reading_inputs.py",
                    "source/app/schemas/research_reading.py",
                    "source/app/repositories/research_readings.py",
                    "source/app/api/v1/endpoints/research_readings.py",
                }
            )
            if research.get("reader_version") in {
                "research-reading-v21",
                "research-reading-v22",
                "research-reading-v23",
                "research-reading-v24",
                "research-reading-v25",
                "research-reading-v26",
                "research-reading-v27",
                "research-reading-v28",
            }:
                required.update(
                    "source/app/" + name
                    for name in (
                        "services/research_macro_capture.py",
                        "services/research_macro_reading.py",
                        "services/research_macro_analysis.py",
                        "services/research_macro_expectations.py",
                        "services/research_macro_pairing.py",
                        "services/research_macro_reactions.py",
                        "services/research_macro_native_forecasts.py",
                        "services/research_macro_release_heads.py",
                        "schemas/research_macro_analysis.py",
                        "schemas/research_macro_reading.py",
                        "schemas/research_macro_release_context.py",
                        "schemas/research_macro_expectations.py",
                    )
                )
            if research.get("reader_version") in {
                "research-reading-v22",
                "research-reading-v23",
                "research-reading-v24",
                "research-reading-v25",
                "research-reading-v26",
                "research-reading-v27",
                "research-reading-v28",
            }:
                required.update(
                    "source/app/" + name
                    for name in (
                        "schemas/research_dynamic_horizons.py",
                        "services/research_dynamic_horizons.py",
                    )
                )
        if not required <= expected.keys():
            return "research_resources_missing"
        source = archive.read(PREFIX + reader).decode("utf-8")
        version = re.findall(r'^export const REASONING_VERSION = "([^"]+)";', source, re.MULTILINE)
        if version != [research.get("reader_version")]:
            return "research_reader_version_mismatch"
    execution = manifest.get("execution")
    if execution is None and any(
        name.startswith("source/app/")
        and name.endswith(
            ("execution_basis.py", "execution_report_inputs.py", "execution_equity.py")
        )
        for name in expected
    ):
        return "execution_metadata_missing"
    if execution is not None:
        if (
            not isinstance(execution, dict)
            or execution.get("schema_version") != "execution-journal-20261024-v1"
            or execution.get("deployment") != "explicit_offline_migration"
            or execution.get("scope") != "account_and_fill_journal"
            or execution.get("order_execution_authority") != "none"
        ):
            return "execution_metadata_invalid"
        required_execution = {
            "source/app/" + name
            for name in (
                "domain/__init__.py",
                "domain/execution/__init__.py",
                "domain/execution/contracts.py",
                "domain/execution/positions.py",
                "domain/execution/cash_contracts.py",
                "domain/execution/cash.py",
                "schemas/execution_import.py",
                "schemas/execution_statement.py",
                "schemas/execution_api.py",
                "db/models/execution.py",
                "db/migrations/execution_journal_20261024_v1.json",
                "repositories/execution_journal.py",
                "services/execution_journal.py",
                "services/execution_accounts.py",
                "core/execution_schema.py",
                "core/execution_readiness.py",
                "api/v1/endpoints/execution.py",
                "integrations/okx_strategy_statement.py",
            )
        }
        required_execution.add("source/scripts/migrate_execution_ledger.py")
        if not required_execution <= expected.keys():
            return "execution_resources_missing"
        raw = archive.read(PREFIX + "source/app/db/migrations/execution_journal_20261024_v1.json")
        actual_pair = migration_hash.candidate_digests(raw)
        source = archive.read(PREFIX + "source/app/core/execution_schema.py").decode("utf-8")
        try:
            resource_version = json.loads(raw).get("version")
        except (ValueError, AttributeError):
            return "execution_schema_resource_mismatch"
        if (
            execution.get("resource_sha256") not in actual_pair
            or resource_version != execution["schema_version"]
            or re.findall(r'^VERSION = "([^"]+)"', source, flags=re.MULTILINE)
            != [execution["schema_version"]]
            or _declared_checksum(source) not in actual_pair
        ):
            return "execution_schema_resource_mismatch"
        account_guard = execution.get("account_guard")
        accounts_source = archive.read(PREFIX + "source/app/services/execution_accounts.py").decode(
            "utf-8"
        )
        if "account_registration_schema" in accounts_source and not isinstance(account_guard, dict):
            return "account_guard_metadata_missing"
        if account_guard is not None:
            if (
                not isinstance(account_guard, dict)
                or account_guard.get("scope") != "account_registration_events"
                or account_guard.get("deployment") != "explicit_offline_migration"
                or account_guard.get("order_execution_authority") != "none"
            ):
                return "account_guard_metadata_invalid"
            guard_schema = "source/app/core/account_registration_schema.py"
            guard_resource = "source/app/db/migrations/account_registration_guard_20261031_v1.json"
            required_guard = {
                guard_schema,
                guard_resource,
                "source/scripts/migrate_account_registration_guard.py",
            }
            if not required_guard <= expected.keys():
                return "account_guard_resources_missing"
            raw = archive.read(PREFIX + guard_resource)
            actual_pair = migration_hash.candidate_digests(raw)
            source = archive.read(PREFIX + guard_schema).decode("utf-8")
            try:
                version = json.loads(raw).get("version")
            except (ValueError, AttributeError):
                return "account_guard_schema_resource_mismatch"
            if (
                account_guard.get("resource_sha256") not in actual_pair
                or version != account_guard.get("schema_version")
                or re.findall(r'^VERSION = "([^"]+)"', source, flags=re.MULTILINE) != [version]
                or _declared_checksum(source) not in actual_pair
            ):
                return "account_guard_schema_resource_mismatch"
        statements = execution.get("statements")
        entrypoint = archive.read(PREFIX + "source/app/api/v1/endpoints/execution.py").decode(
            "utf-8"
        )
        if "execution_statements" in entrypoint and not isinstance(statements, dict):
            return "statement_metadata_missing"
        if statements is not None:
            if (
                not isinstance(statements, dict)
                or statements.get("scope") != "reported_statement_observations"
                or statements.get("deployment") != "explicit_offline_migration"
                or statements.get("source_validation") != "importer_asserted"
                or statements.get("order_execution_authority") != "none"
            ):
                return "statement_metadata_invalid"
            required_statements = {
                "source/app/" + name
                for name in (
                    "api/v1/endpoints/execution_statements.py",
                    "db/models/execution_statement.py",
                    "repositories/execution_statement.py",
                    "services/execution_statement.py",
                    "core/execution_statement_schema.py",
                    "core/execution_statement_readiness.py",
                    "db/migrations/execution_statements_20261025_v1.json",
                )
            } | {"source/scripts/migrate_execution_statements.py"}
            if not required_statements <= expected.keys():
                return "statement_resources_missing"
            raw = archive.read(
                PREFIX + "source/app/db/migrations/execution_statements_20261025_v1.json"
            )
            actual_pair = migration_hash.candidate_digests(raw)
            source = archive.read(PREFIX + "source/app/core/execution_statement_schema.py").decode(
                "utf-8"
            )
            try:
                version = json.loads(raw).get("version")
            except (ValueError, AttributeError):
                return "statement_schema_resource_mismatch"
            if (
                statements.get("resource_sha256") not in actual_pair
                or version != statements.get("schema_version")
                or re.findall(r'^VERSION = "([^"]+)"', source, flags=re.MULTILINE) != [version]
                or _declared_checksum(source) not in actual_pair
            ):
                return "statement_schema_resource_mismatch"
        cash = execution.get("cash")
        entrypoint = archive.read(PREFIX + "source/app/api/v1/endpoints/execution.py").decode(
            "utf-8"
        )
        if "execution_cash" in entrypoint and not isinstance(cash, dict):
            return "cash_metadata_missing"
        if cash is not None:
            if (
                not isinstance(cash, dict)
                or cash.get("scope") != "native_cash_events"
                or cash.get("deployment") != "explicit_offline_migration"
                or cash.get("source_validation") != "importer_asserted"
                or cash.get("order_execution_authority") != "none"
            ):
                return "cash_metadata_invalid"
            required_cash = {
                "source/app/" + name
                for name in (
                    "api/v1/endpoints/execution_cash.py",
                    "schemas/execution_cash.py",
                    "db/models/execution_cash.py",
                    "repositories/execution_cash.py",
                    "services/execution_cash.py",
                    "core/execution_cash_schema.py",
                    "core/execution_cash_readiness.py",
                    "db/migrations/execution_cash_20261025_v1.json",
                )
            } | {"source/scripts/migrate_execution_cash.py"}
            if not required_cash <= expected.keys():
                return "cash_resources_missing"
            raw = archive.read(PREFIX + "source/app/db/migrations/execution_cash_20261025_v1.json")
            actual_pair = migration_hash.candidate_digests(raw)
            source = archive.read(PREFIX + "source/app/core/execution_cash_schema.py").decode(
                "utf-8"
            )
            try:
                version = json.loads(raw).get("version")
            except (ValueError, AttributeError):
                return "cash_schema_resource_mismatch"
            if (
                cash.get("resource_sha256") not in actual_pair
                or version != cash.get("schema_version")
                or re.findall(r'^VERSION = "([^"]+)"', source, flags=re.MULTILINE) != [version]
                or _declared_checksum(source) not in actual_pair
            ):
                return "cash_schema_resource_mismatch"
        basis = execution.get("basis")
        entrypoint = archive.read(PREFIX + "source/app/api/v1/endpoints/execution.py").decode(
            "utf-8"
        )
        if "execution_basis" in entrypoint and not isinstance(basis, dict):
            return "basis_metadata_missing"
        if basis is not None:
            if (
                not isinstance(basis, dict)
                or basis.get("scope") != "opening_and_coverage_journal"
                or basis.get("deployment") != "explicit_offline_migration"
                or basis.get("source_validation") != "importer_asserted"
                or basis.get("order_execution_authority") != "none"
            ):
                return "basis_metadata_invalid"
            required_basis = {
                "source/app/" + name
                for name in (
                    "api/v1/endpoints/execution_basis.py",
                    "schemas/execution_basis.py",
                    "db/models/execution_basis.py",
                    "repositories/execution_basis.py",
                    "services/execution_basis.py",
                    "services/execution_basis_coverage.py",
                    "schemas/execution_basis_api.py",
                    "core/execution_basis_schema.py",
                    "core/execution_basis_readiness.py",
                    "db/migrations/execution_basis_20261025_v1.json",
                )
            } | {"source/scripts/migrate_execution_basis.py"}
            if not required_basis <= expected.keys():
                return "basis_resources_missing"
            raw = archive.read(PREFIX + "source/app/db/migrations/execution_basis_20261025_v1.json")
            actual_pair = migration_hash.candidate_digests(raw)
            source = archive.read(PREFIX + "source/app/core/execution_basis_schema.py").decode(
                "utf-8"
            )
            try:
                version = json.loads(raw).get("version")
            except (ValueError, AttributeError):
                return "basis_schema_resource_mismatch"
            if (
                basis.get("resource_sha256") not in actual_pair
                or version != basis.get("schema_version")
                or re.findall(r'^VERSION = "([^"]+)"', source, flags=re.MULTILINE) != [version]
                or _declared_checksum(source) not in actual_pair
            ):
                return "basis_schema_resource_mismatch"
        report_input = execution.get("report_inputs")
        if "execution_report_inputs" in entrypoint and not isinstance(report_input, dict):
            return "report_input_metadata_missing"
        if report_input is not None:
            if (
                not isinstance(report_input, dict)
                or report_input.get("scope") != "account_report_prerequisites"
                or report_input.get("deployment") != "explicit_offline_migration"
                or report_input.get("source_validation") != "importer_asserted"
                or report_input.get("order_execution_authority") != "none"
                or not isinstance(execution.get("basis"), dict)
                or not isinstance(execution.get("cash"), dict)
            ):
                return "report_input_metadata_invalid"
            required_report_input = {
                "source/app/" + name
                for name in (
                    "api/v1/endpoints/execution_report_inputs.py",
                    "schemas/execution_report_inputs.py",
                    "schemas/execution_account_report.py",
                    "schemas/execution_settlement.py",
                    "db/models/execution_report_inputs.py",
                    "repositories/execution_report_inputs.py",
                    "services/execution_report_inputs.py",
                    "domain/execution/fx.py",
                    "core/execution_report_schema.py",
                    "core/execution_report_readiness.py",
                    "db/migrations/execution_report_inputs_20261026_v1.json",
                )
            } | {"source/scripts/migrate_execution_report_inputs.py"}
            if not required_report_input <= expected.keys():
                return "report_input_resources_missing"
            raw = archive.read(
                PREFIX + "source/app/db/migrations/execution_report_inputs_20261026_v1.json"
            )
            actual_pair = migration_hash.candidate_digests(raw)
            source = archive.read(PREFIX + "source/app/core/execution_report_schema.py").decode(
                "utf-8"
            )
            try:
                version = json.loads(raw).get("version")
            except (ValueError, AttributeError):
                return "report_input_schema_resource_mismatch"
            wire = report_input.get("wire_contract_version")
            boundary_source = "source/app/schemas/execution_account_boundaries.py"
            input_source = archive.read(
                PREFIX + "source/app/schemas/execution_report_inputs.py"
            ).decode("utf-8")
            if (
                boundary_source in expected or "execution_account_boundaries" in input_source
            ) and wire is None:
                return "report_input_wire_metadata_missing"
            if wire is not None:
                if wire != "account-report-inputs-wire-v2":
                    return "report_input_wire_metadata_invalid"
                required_wire = {
                    boundary_source,
                    "source/app/services/execution_boundary_references.py",
                    "source/app/services/execution_source_rounding.py",
                }
                if not required_wire <= expected.keys():
                    return "report_input_resources_missing"
                wire_source = archive.read(PREFIX + boundary_source).decode("utf-8")
                if re.findall(r'^WIRE_VERSION = "([^"]+)"', wire_source, flags=re.MULTILINE) != [
                    wire
                ]:
                    return "report_input_wire_metadata_invalid"
            if (
                report_input.get("resource_sha256") not in actual_pair
                or version != report_input.get("schema_version")
                or re.findall(r'^VERSION = "([^"]+)"', source, flags=re.MULTILINE) != [version]
                or _declared_checksum(source) not in actual_pair
            ):
                return "report_input_schema_resource_mismatch"
        equity_report = execution.get("equity_reports")
        if (
            "execution_equity" in entrypoint
            or "source/app/core/execution_equity_report_schema.py" in expected
        ) and not isinstance(equity_report, dict):
            return "equity_report_metadata_missing"
        if equity_report is not None:
            if (
                not isinstance(equity_report, dict)
                or equity_report.get("scope") != "source_equity_reports"
                or equity_report.get("deployment") != "explicit_offline_migration"
                or equity_report.get("source_validation") != "importer_asserted"
                or equity_report.get("order_execution_authority") != "none"
                or equity_report.get("capture_version") != "equity-input-capture-v1"
                or not isinstance(report_input, dict)
            ):
                return "equity_report_metadata_invalid"
            required_equity = {
                "source/app/" + name
                for name in (
                    "api/v1/endpoints/execution_equity.py",
                    "schemas/execution_equity.py",
                    "schemas/execution_equity_api.py",
                    "schemas/execution_equity_reports.py",
                    "services/execution_equity.py",
                    "services/execution_equity_reader.py",
                    "services/execution_equity_reports.py",
                    "repositories/execution_equity_reports.py",
                    "db/models/execution_equity_reports.py",
                    "core/execution_equity_report_schema.py",
                    "core/execution_equity_report_readiness.py",
                    "db/migrations/execution_equity_reports_20261026_v1.json",
                )
            } | {"source/scripts/migrate_execution_equity_reports.py"}
            if not required_equity <= expected.keys():
                return "equity_report_resources_missing"
            raw = archive.read(
                PREFIX + "source/app/db/migrations/execution_equity_reports_20261026_v1.json"
            )
            source = archive.read(
                PREFIX + "source/app/core/execution_equity_report_schema.py"
            ).decode("utf-8")
            calculator = archive.read(PREFIX + "source/app/services/execution_equity.py").decode(
                "utf-8"
            )
            digest_pair = migration_hash.candidate_digests(raw)
            try:
                version = json.loads(raw).get("version")
            except (ValueError, AttributeError):
                return "equity_report_schema_resource_mismatch"
            if (
                equity_report.get("resource_sha256") not in digest_pair
                or version != equity_report.get("schema_version")
                or re.findall(r'^VERSION = "([^"]+)"', source, flags=re.MULTILINE) != [version]
                or _declared_checksum(source) not in digest_pair
                or re.findall(r'^VERSION = "([^"]+)"', calculator, flags=re.MULTILINE)
                != [equity_report.get("formula_version")]
            ):
                return "equity_report_schema_resource_mismatch"
    return None


def verify(archive_path: Path, extract: bool) -> dict:
    result: dict = {
        "archive": str(archive_path),
        "secret_scan": "not_run",
        "violations": [],
        "structure": "not_run",
        "manifest_parse": "not_run",
        "integrity": "not_run",
        "extraction": "skipped",
        "sensitive_cleanup_status": "not_applicable",
        "ok": False,
    }
    if not archive_path.is_file():
        result["structure"] = f"archive missing: {archive_path}"
        return result
    sidecar = archive_path.with_suffix(".zip.sha256")
    if sidecar.is_file():
        words = sidecar.read_text(encoding="utf-8").split()
        with archive_path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        result["sha256_sidecar"] = "pass" if words and words[0] == digest else "fail"
        if result["sha256_sidecar"] != "pass":
            return result
    try:
        archive = zipfile.ZipFile(archive_path)
    except zipfile.BadZipFile:
        result["structure"] = "fail: invalid_archive"
        return result
    with archive:
        members = {name: _strip_prefix(name) for name in archive.namelist()}
        manifest_name = next(
            (name for name in members.values() if name == "PACKAGE-MANIFEST.json"), None
        )
        try:
            manifest = json.loads(archive.read(PREFIX + "PACKAGE-MANIFEST.json").decode("utf-8"))
            result["manifest_parse"] = "pass"
        except (KeyError, ValueError) as error:
            result["manifest_parse"] = f"fail: {type(error).__name__}"
            return result
        if not isinstance(manifest, dict):
            result["manifest_parse"] = "fail: invalid_shape"
            return result
        try:
            problem = verify_integrity(archive, manifest)
        except (zipfile.BadZipFile, OSError, RuntimeError, UnicodeError):
            problem = "archive_unreadable"
        result["integrity"] = "fail: " + problem if problem else "pass"
        if problem:
            return result

        # The operator requires the complete local config in every private
        # portable. Check the archived bytes against the builder's manifest.
        env_name = PREFIX + "source/.env"
        if not manifest.get("embeds_local_env") or not manifest.get("contains_secrets"):
            result["structure"] = "fail: manifest does not declare embedded source/.env"
            return result
        if env_name not in archive.namelist():
            result["structure"] = "fail: embedded source/.env missing"
            return result
        env_bytes = archive.read(env_name)
        expected_env_hash = (manifest.get("files") or {}).get("source/.env")
        if not env_bytes or hashlib.sha256(env_bytes).hexdigest() != expected_env_hash:
            result["structure"] = "fail: embedded source/.env is empty or differs from manifest"
            return result
        allowed = {"source/.env"}
        violations = collect_secret_violations(
            (name for name in members.values() if name != manifest_name),
            lambda name: archive.read(PREFIX + name).decode("utf-8", errors="ignore"),
            allowed_names=allowed,
        )
        result["violations"] = violations
        result["secret_scan"] = "fail" if violations else "pass"
        if violations:
            return result

        present = set(members.values())
        missing = [required for required in REQUIRED_MEMBERS if required not in present]
        result["structure"] = "pass" if not missing else f"fail: missing {missing}"
        if missing:
            return result

        if not extract:
            result["ok"] = True
            return result

        tmp = Path(tempfile.mkdtemp(prefix="cis_portable_verify_"))
        try:
            archive.extractall(tmp)
            flat = {path.relative_to(tmp).as_posix() for path in tmp.rglob("*") if path.is_file()}
            credential_files = sorted(
                name
                for name in flat
                if credential_filename_violation(name)
                and name != env_name
                and not _runtime_public_artifact(name)
            )
            if credential_files:
                result["extraction"] = f"fail: credential files on disk {credential_files[:10]}"
                return result
            bundle_root = tmp / PREFIX.rstrip("/")
            if not (bundle_root / "source/runtime_python/python.exe").is_file():
                result["extraction"] = "fail: embedded runtime missing after extract"
                return result
            result["extraction"] = "pass"
            result["ok"] = True
        finally:
            try:
                shutil.rmtree(tmp)
                result["sensitive_cleanup_status"] = "clean"
            except OSError:
                result["sensitive_cleanup_status"] = "failed"
                result["ok"] = False
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--extract", action="store_true", help="verify on-disk layout")
    args = parser.parse_args()
    result = verify(args.archive, extract=args.extract)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
