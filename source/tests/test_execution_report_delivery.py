"""Prerequisite capability cannot ship without its source graph and checked DDL."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_execution_basis_delivery import rewrite_package
from test_execution_report_schema import database as database_fixture
from test_portable_execution_delivery import execution_bundle

from app.core.execution_report_schema import RESOURCE_SHA256, VERSION
from scripts.build_private_portable import execution_metadata
from scripts.verify_portable_package import verify

database = database_fixture
ROOT = Path(__file__).resolve().parents[2]
REQUIRED = (
    "api/v1/endpoints/execution_report_inputs.py",
    "schemas/execution_report_inputs.py",
    "schemas/execution_account_report.py",
    "schemas/execution_account_boundaries.py",
    "schemas/execution_settlement.py",
    "db/models/execution_report_inputs.py",
    "repositories/execution_report_inputs.py",
    "services/execution_report_inputs.py",
    "services/execution_boundary_references.py",
    "services/execution_source_rounding.py",
    "domain/execution/fx.py",
    "core/execution_report_schema.py",
    "core/execution_report_readiness.py",
    "db/migrations/execution_report_inputs_20261026_v1.json",
)


def test_manifest_declares_prerequisites_without_account_result_or_order_authority():
    value = execution_metadata(ROOT)["report_inputs"]
    assert value == dict(
        schema_version=VERSION,
        resource_sha256=RESOURCE_SHA256,
        deployment="explicit_offline_migration",
        scope="account_report_prerequisites",
        source_validation="importer_asserted",
        order_execution_authority="none",
        wire_contract_version="account-report-inputs-wire-v2",
    )


@pytest.mark.parametrize("change", ["missing", "invalid", "source"])
def test_wire_version_cannot_disappear_or_be_rehashed_to_an_unsupported_contract(tmp_path, change):
    path = execution_bundle(tmp_path)

    def mutate(files, manifest):
        if change == "missing":
            del manifest["execution"]["report_inputs"]["wire_contract_version"]
        elif change == "invalid":
            manifest["execution"]["report_inputs"]["wire_contract_version"] = "unknown"
        else:
            key = "source/app/schemas/execution_account_boundaries.py"
            files[key] = files[key].replace(
                b'WIRE_VERSION = "account-report-inputs-wire-v2"', b'WIRE_VERSION = "unregistered"'
            )

    rewrite_package(path, mutate)
    result = verify(path, extract=True)
    code = (
        "report_input_wire_metadata_missing"
        if change == "missing"
        else "report_input_wire_metadata_invalid"
    )
    assert result["integrity"] == "fail: " + code and result["extraction"] == "skipped"


@pytest.mark.parametrize(
    "missing",
    ["source/app/" + name for name in REQUIRED]
    + [
        "source/scripts/migrate_execution_report_inputs.py",
    ],
)
def test_missing_runtime_or_ddl_is_rejected_before_extraction(tmp_path, missing):
    result = verify(execution_bundle(tmp_path, missing=missing), extract=True)
    assert result["integrity"] == "fail: report_input_resources_missing"
    assert result["extraction"] == "skipped"


@pytest.mark.parametrize("change", ["metadata", "scope", "authority", "resource", "execution"])
def test_missing_or_rehashed_metadata_cannot_hide_capability(tmp_path, change):
    path = execution_bundle(tmp_path)

    def mutation(files, manifest):
        if change == "metadata":
            del manifest["execution"]["report_inputs"]
        elif change == "execution":
            del manifest["execution"]
        elif change == "resource":
            name = "source/app/db/migrations/execution_report_inputs_20261026_v1.json"
            files[name] = b'{"version":"unregistered"}'
            manifest["execution"]["report_inputs"]["resource_sha256"] = hashlib.sha256(
                files[name]
            ).hexdigest()
        else:
            field = "scope" if change == "scope" else "order_execution_authority"
            manifest["execution"]["report_inputs"][field] = "enabled"

    rewrite_package(path, mutation)
    result = verify(path, extract=True)
    expected = {
        "metadata": "report_input_metadata_missing",
        "scope": "report_input_metadata_invalid",
        "authority": "report_input_metadata_invalid",
        "resource": "report_input_schema_resource_mismatch",
        "execution": "execution_metadata_missing",
    }[change]
    assert result["integrity"] == "fail: " + expected and result["extraction"] == "skipped"


def run_cli(path, *args):
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "source/scripts/migrate_execution_report_inputs.py"),
            "--database",
            str(path),
            *args,
        ],
        cwd=ROOT / "source",
        env=os.environ,
        text=True,
        capture_output=True,
    )


def test_cli_inspects_without_mutation_then_applies_only_explicitly(database):
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    inspected = run_cli(database)
    assert (
        inspected.returncode == 0 and json.loads(inspected.stdout)["status"] == "migration_required"
    )
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    applied = run_cli(database, "--apply")
    assert applied.returncode == 0 and json.loads(applied.stdout)["applied"] is True


def test_cli_does_not_create_missing_database(tmp_path):
    path = tmp_path / "missing.db"
    result = run_cli(path, "--apply")
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "blocked"
    assert not path.exists()
