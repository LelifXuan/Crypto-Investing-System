"""New execution manifests must carry a complete, checked offline extension."""

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from scripts.build_private_portable import PREFIX, execution_metadata
from scripts.verify_portable_package import verify
from tests.test_portable_research_delivery import bundle


def execution_bundle(tmp_path, *, missing=None, corrupt=None):
    root = Path(__file__).resolve().parents[2]
    path = bundle(tmp_path)
    with zipfile.ZipFile(path) as archive:
        files = {
            name.removeprefix(PREFIX): archive.read(name)
            for name in archive.namelist()
            if not name.endswith("PACKAGE-MANIFEST.json")
        }
    for source in (root / "source/app").rglob("*.py"):
        files[source.relative_to(root).as_posix()] = source.read_bytes()
    for name in (
        "source/app/db/migrations/account_registration_guard_20261031_v1.json",
        "source/scripts/migrate_account_registration_guard.py",
        "source/app/db/migrations/execution_journal_20261024_v1.json",
        "source/scripts/migrate_execution_ledger.py",
        "source/app/db/migrations/execution_statements_20261025_v1.json",
        "source/scripts/migrate_execution_statements.py",
        "source/app/db/migrations/execution_cash_20261025_v1.json",
        "source/scripts/migrate_execution_cash.py",
        "source/app/db/migrations/execution_basis_20261025_v1.json",
        "source/scripts/migrate_execution_basis.py",
        "source/app/db/migrations/execution_report_inputs_20261026_v1.json",
        "source/scripts/migrate_execution_report_inputs.py",
        "source/app/db/migrations/execution_equity_reports_20261026_v1.json",
        "source/scripts/migrate_execution_equity_reports.py",
    ):
        files[name] = (root / name).read_bytes()
    metadata = execution_metadata(root)
    if missing:
        del files[missing]
    if corrupt:
        files["source/app/db/migrations/execution_journal_20261024_v1.json"] = corrupt
        metadata["resource_sha256"] = hashlib.sha256(corrupt).hexdigest()
    manifest = {
        "embeds_local_env": True,
        "contains_secrets": True,
        "execution": metadata,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(PREFIX + name, data)
        archive.writestr(PREFIX + "PACKAGE-MANIFEST.json", json.dumps(manifest))
    return path


@pytest.mark.parametrize(
    "missing",
    [
        None,
        "source/app/core/execution_readiness.py",
        "source/app/db/migrations/execution_journal_20261024_v1.json",
        "source/scripts/migrate_execution_ledger.py",
    ],
)
def test_execution_delivery_requires_all_runtime_and_migration_dependencies(tmp_path, missing):
    result = verify(execution_bundle(tmp_path, missing=missing), extract=False)
    assert result["ok"] is (missing is None), result
    assert result["integrity"] == ("fail: execution_resources_missing" if missing else "pass")


@pytest.mark.parametrize("corrupt", [b"{", b"[]", b'{"version":"wrong"}'])
def test_rehashed_invalid_resource_is_rejected_without_extraction(tmp_path, corrupt):
    result = verify(execution_bundle(tmp_path, corrupt=corrupt), extract=True)
    assert result["integrity"] == "fail: execution_schema_resource_mismatch"
    assert result["extraction"] == "skipped"


def test_builder_checks_resource_without_opening_a_database(tmp_path):
    root = Path(__file__).resolve().parents[2]
    metadata = execution_metadata(root)
    assert metadata["scope"] == "account_and_fill_journal"
    assert metadata["deployment"] == "explicit_offline_migration"
    assert metadata["order_execution_authority"] == "none"
    schema = tmp_path / "source/app/core/execution_schema.py"
    schema.parent.mkdir(parents=True)
    schema.write_text((root / "source/app/core/execution_schema.py").read_text(), encoding="utf-8")
    resource = tmp_path / "source/app/db/migrations/execution_journal_20261024_v1.json"
    resource.parent.mkdir(parents=True)
    resource.write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="migration resource"):
        execution_metadata(tmp_path)


@pytest.mark.parametrize(
    "missing",
    [
        "source/app/core/account_registration_schema.py",
        "source/app/db/migrations/account_registration_guard_20261031_v1.json",
        "source/scripts/migrate_account_registration_guard.py",
    ],
)
def test_account_guard_delivery_needs_migration_and_runtime_sources(tmp_path, missing):
    result = verify(execution_bundle(tmp_path, missing=missing), extract=True)
    assert result["integrity"] == "fail: account_guard_resources_missing"
    assert result["extraction"] == "skipped"


@pytest.mark.parametrize("change", ["metadata", "scope", "resource"])
def test_account_guard_delivery_rejects_invalid_metadata_or_rehashed_resource(tmp_path, change):
    path = execution_bundle(tmp_path)
    with zipfile.ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    manifest_key = PREFIX + "PACKAGE-MANIFEST.json"
    manifest = json.loads(files[manifest_key])
    if change == "metadata":
        del manifest["execution"]["account_guard"]
        reason = "account_guard_metadata_missing"
    elif change == "scope":
        manifest["execution"]["account_guard"]["scope"] = "other"
        reason = "account_guard_metadata_invalid"
    else:
        relative = "source/app/db/migrations/account_registration_guard_20261031_v1.json"
        files[PREFIX + relative] = b'{"version":"unregistered"}'
        digest = hashlib.sha256(files[PREFIX + relative]).hexdigest()
        manifest["files"][relative] = digest
        manifest["execution"]["account_guard"]["resource_sha256"] = digest
        reason = "account_guard_schema_resource_mismatch"
    files[manifest_key] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    result = verify(path, extract=True)
    assert result["integrity"] == "fail: " + reason
    assert result["extraction"] == "skipped"


@pytest.mark.parametrize(
    "missing",
    [
        "source/app/api/v1/endpoints/execution_statements.py",
        "source/app/core/execution_statement_schema.py",
        "source/app/core/execution_statement_readiness.py",
        "source/app/db/models/execution_statement.py",
        "source/app/repositories/execution_statement.py",
        "source/app/services/execution_statement.py",
        "source/app/db/migrations/execution_statements_20261025_v1.json",
        "source/scripts/migrate_execution_statements.py",
    ],
)
def test_statement_delivery_requires_complete_runtime_and_migration_resources(tmp_path, missing):
    result = verify(execution_bundle(tmp_path, missing=missing), extract=False)
    assert result["integrity"] == "fail: statement_resources_missing"
    assert result["extraction"] == "skipped"


@pytest.mark.parametrize("change", ["metadata", "resource", "authority"])
def test_statement_delivery_rejects_missing_metadata_and_rehashed_corruption(tmp_path, change):
    path = execution_bundle(tmp_path)
    with zipfile.ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    manifest_key = PREFIX + "PACKAGE-MANIFEST.json"
    manifest = json.loads(files[manifest_key])
    if change == "metadata":
        del manifest["execution"]["statements"]
        expected = "statement_metadata_missing"
    elif change == "authority":
        manifest["execution"]["statements"]["order_execution_authority"] = "enabled"
        expected = "statement_metadata_invalid"
    else:
        relative = "source/app/db/migrations/execution_statements_20261025_v1.json"
        files[PREFIX + relative] = b'{"version":"wrong"}'
        sha = hashlib.sha256(files[PREFIX + relative]).hexdigest()
        manifest["files"][relative] = sha
        manifest["execution"]["statements"]["resource_sha256"] = sha
        expected = "statement_schema_resource_mismatch"
    files[manifest_key] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    assert verify(path, extract=False)["integrity"] == "fail: " + expected
