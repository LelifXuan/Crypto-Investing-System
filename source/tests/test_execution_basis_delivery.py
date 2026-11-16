"""Canonical basis routes and sealed additive migration must ship together."""

import hashlib
import importlib
import json
import zipfile
from pathlib import Path

import pytest

from app.core.execution_basis_schema import RESOURCE_SHA256, VERSION
from app.main import create_app
from scripts.build_private_portable import PREFIX, execution_metadata
from scripts.verify_portable_package import verify
from tests.test_portable_execution_delivery import execution_bundle

ROOT = Path(__file__).resolve().parents[2]
RESOURCE = "source/app/db/migrations/execution_basis_20261025_v1.json"
REQUIRED = (
    "source/app/api/v1/endpoints/execution_basis.py",
    "source/app/schemas/execution_basis.py",
    "source/app/schemas/execution_basis_api.py",
    "source/app/db/models/execution_basis.py",
    "source/app/repositories/execution_basis.py",
    "source/app/services/execution_basis.py",
    "source/app/services/execution_basis_coverage.py",
    "source/app/core/execution_basis_schema.py",
    "source/app/core/execution_basis_readiness.py",
    RESOURCE,
    "source/scripts/migrate_execution_basis.py",
)


def rewrite_package(path, mutate):
    with zipfile.ZipFile(path) as archive:
        payloads = {
            name.removeprefix(PREFIX): archive.read(name)
            for name in archive.namelist()
            if not name.endswith("PACKAGE-MANIFEST.json")
        }
        manifest = json.loads(archive.read(PREFIX + "PACKAGE-MANIFEST.json"))
    mutate(payloads, manifest)
    manifest["files"] = {name: hashlib.sha256(raw).hexdigest() for name, raw in payloads.items()}
    with zipfile.ZipFile(path, "w") as archive:
        for name, raw in payloads.items():
            archive.writestr(PREFIX + name, raw)
        archive.writestr(PREFIX + "PACKAGE-MANIFEST.json", json.dumps(manifest))


def test_default_router_and_module_origins_are_canonical():
    paths = create_app(enable_lifespan=False).openapi()["paths"]
    base = "/api/v1/execution/basis-facts"
    assert {"get", "post"} <= paths[base].keys()
    assert base + "/import-receipts/{request_id}" in paths
    assert base + "/{fact_id}" in paths
    for name in (
        "app.api.v1.endpoints.execution_basis",
        "app.schemas.execution_basis",
        "app.schemas.execution_basis_api",
        "app.db.models.execution_basis",
        "app.repositories.execution_basis",
        "app.services.execution_basis",
        "app.services.execution_basis_coverage",
        "app.core.execution_basis_schema",
        "app.core.execution_basis_readiness",
    ):
        module = importlib.import_module(name)
        assert Path(module.__file__).is_relative_to(ROOT / "source/app")


def test_builder_metadata_and_archive_are_complete_without_a_database(tmp_path):
    metadata = execution_metadata(ROOT)["basis"]
    assert metadata == {
        "schema_version": VERSION,
        "resource_sha256": RESOURCE_SHA256,
        "deployment": "explicit_offline_migration",
        "scope": "opening_and_coverage_journal",
        "source_validation": "importer_asserted",
        "order_execution_authority": "none",
    }
    result = verify(execution_bundle(tmp_path), extract=False)
    assert result["ok"] and result["integrity"] == "pass", result


@pytest.mark.parametrize("missing", REQUIRED)
def test_missing_basis_resource_rejects_before_extraction(tmp_path, missing):
    result = verify(execution_bundle(tmp_path, missing=missing), extract=True)
    assert result["integrity"] == "fail: basis_resources_missing"
    assert result["extraction"] == "skipped"


@pytest.mark.parametrize(
    "change,reason",
    [
        ("metadata", "basis_metadata_missing"),
        ("scope", "basis_metadata_invalid"),
        ("authority", "basis_metadata_invalid"),
        ("execution", "execution_metadata_missing"),
        ("rehashed_resource", "basis_schema_resource_mismatch"),
    ],
)
def test_basis_metadata_and_rehashed_resource_cannot_hide_missing_capability(
    tmp_path, change, reason
):
    path = execution_bundle(tmp_path)

    def mutate(files, manifest):
        if change == "metadata":
            del manifest["execution"]["basis"]
        elif change == "execution":
            del manifest["execution"]
        elif change == "rehashed_resource":
            files[RESOURCE] = b'{"version":"unregistered"}'
            manifest["execution"]["basis"]["resource_sha256"] = hashlib.sha256(
                files[RESOURCE]
            ).hexdigest()
        else:
            field = "scope" if change == "scope" else "order_execution_authority"
            manifest["execution"]["basis"][field] = "enabled"

    rewrite_package(path, mutate)
    result = verify(path, extract=True)
    assert result["integrity"] == "fail: " + reason
    assert result["extraction"] == "skipped"


def test_actual_legacy_package_without_basis_capability_remains_valid(tmp_path):
    path = execution_bundle(tmp_path)

    def mutate(files, manifest):
        for name in REQUIRED:
            del files[name]
        # This fixture represents a package predating both dependent
        # capabilities, not a new report-input router with its parent removed.
        for name in tuple(files):
            if any(
                marker in name
                for marker in (
                    "execution_report_inputs",
                    "execution_report_schema",
                    "execution_report_readiness",
                    "execution_equity",
                    "execution_account_boundaries",
                    "execution_boundary_references",
                    "execution_source_rounding",
                )
            ):
                del files[name]
        endpoint = "source/app/api/v1/endpoints/execution.py"
        files[endpoint] = (
            files[endpoint]
            .replace(
                b"from app.api.v1.endpoints.execution_basis import router as basis_router\n", b""
            )
            .replace(b"router.include_router(basis_router)\n", b"")
            .replace(
                b"from app.api.v1.endpoints.execution_report_inputs "
                b"import router as report_inputs_router\n",
                b"",
            )
            .replace(b"router.include_router(report_inputs_router)\n", b"")
            .replace(
                b"from app.api.v1.endpoints.execution_equity import router as equity_router\n", b""
            )
            .replace(b"router.include_router(equity_router)\n", b"")
        )
        del manifest["execution"]["basis"]
        del manifest["execution"]["report_inputs"]
        del manifest["execution"]["equity_reports"]

    rewrite_package(path, mutate)
    result = verify(path, extract=False)
    assert result["ok"] and result["integrity"] == "pass", result
