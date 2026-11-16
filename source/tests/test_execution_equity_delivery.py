"""Published-report capability requires its exact runtime and migration graph."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_execution_basis_delivery import rewrite_package
from test_execution_equity_report_schema import database as database_fixture
from test_portable_execution_delivery import execution_bundle

from app.core.execution_equity_report_schema import RESOURCE_SHA256, VERSION
from scripts.build_private_portable import execution_metadata
from scripts.verify_portable_package import verify

database = database_fixture
ROOT = Path(__file__).resolve().parents[2]
REQUIRED = (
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


def test_builder_advertises_frozen_reports_not_exchange_authority():
    assert execution_metadata(ROOT)["equity_reports"] == dict(
        schema_version=VERSION,
        resource_sha256=RESOURCE_SHA256,
        formula_version="source-reported-equity-period-v1",
        capture_version="equity-input-capture-v1",
        scope="source_equity_reports",
        deployment="explicit_offline_migration",
        source_validation="importer_asserted",
        order_execution_authority="none",
    )


@pytest.mark.parametrize(
    "missing",
    ["source/app/" + item for item in REQUIRED]
    + ["source/scripts/migrate_execution_equity_reports.py"],
)
def test_missing_dependency_blocks_before_extraction(tmp_path, missing):
    result = verify(execution_bundle(tmp_path, missing=missing), extract=True)
    assert (
        result["integrity"] == "fail: equity_report_resources_missing"
        and result["extraction"] == "skipped"
    )


@pytest.mark.parametrize(
    "change", ["metadata", "scope", "formula", "authority", "resource", "hidden_router"]
)
def test_rehashed_metadata_and_capability_cannot_hide_missing_contract(tmp_path, change):
    path = execution_bundle(tmp_path)

    def mutate(files, manifest):
        metadata = manifest["execution"]["equity_reports"]
        if change in {"metadata", "hidden_router"}:
            del manifest["execution"]["equity_reports"]
            if change == "hidden_router":
                name = "source/app/api/v1/endpoints/execution.py"
                files[name] = files[name].replace(b"execution_equity", b"old_equity")
        elif change == "resource":
            name = "source/app/db/migrations/execution_equity_reports_20261026_v1.json"
            files[name] = b'{"version":"unregistered"}'
            metadata["resource_sha256"] = hashlib.sha256(files[name]).hexdigest()
        else:
            field = {
                "scope": "scope",
                "formula": "formula_version",
                "authority": "order_execution_authority",
            }[change]
            metadata[field] = "unknown"

    rewrite_package(path, mutate)
    result = verify(path, extract=True)
    expected = (
        "equity_report_metadata_missing"
        if change in {"metadata", "hidden_router"}
        else "equity_report_schema_resource_mismatch"
        if change in {"formula", "resource"}
        else "equity_report_metadata_invalid"
    )
    assert result["integrity"] == "fail: " + expected and result["extraction"] == "skipped"


def test_cli_is_read_only_until_explicit_apply(database):
    command = [
        sys.executable,
        str(ROOT / "source/scripts/migrate_execution_equity_reports.py"),
        "--database",
        str(database),
    ]
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    result = subprocess.run(
        command, cwd=ROOT / "source", env=os.environ, capture_output=True, text=True
    )
    assert result.returncode == 0 and json.loads(result.stdout)["status"] == "migration_required"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    result = subprocess.run(
        [*command, "--apply"], cwd=ROOT / "source", env=os.environ, capture_output=True, text=True
    )
    assert result.returncode == 0 and json.loads(result.stdout)["status"] == "ready"
