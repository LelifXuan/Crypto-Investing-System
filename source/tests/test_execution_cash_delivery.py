"""Candidate canonical wiring, explicit CLI and synthetic package negatives."""

import hashlib
import importlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx
import pytest
from test_execution_cash_journal import cash as cash_fixture
from test_execution_cash_journal import command
from test_execution_cash_journal import journal as journal_fixture
from test_execution_cash_schema import database as database_fixture

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import execution_cash as endpoint
from app.core import execution_cash_schema as schema
from app.main import create_app
from scripts.build_private_portable import PREFIX, execution_metadata
from scripts.verify_portable_package import verify
from tests.test_portable_execution_delivery import execution_bundle

database = database_fixture
cash = cash_fixture
journal = journal_fixture
BASE = Path(__file__).resolve().parents[2]
OVERLAY = BASE / "source"
SOURCE = OVERLAY


def test_formal_application_routes_and_canonical_module_origins():
    app = create_app(enable_lifespan=False)
    paths = app.openapi()["paths"]
    assert "/api/v1/execution/cash-events" in paths
    assert "/api/v1/execution/fills" in paths
    assert "/api/v1/execution/statement-observations" in paths
    for name in (
        "app.schemas.execution_cash",
        "app.db.models.execution_cash",
        "app.repositories.execution_cash",
        "app.services.execution_cash",
        "app.core.execution_cash_schema",
        "app.core.execution_cash_readiness",
        "app.api.v1.endpoints.execution_cash",
        "app.api.v1.endpoints.execution",
    ):
        module = importlib.import_module(name)
        assert Path(module.__file__).is_relative_to(OVERLAY)


def run_cli(path, *args):
    arguments = [str(SOURCE / "scripts/migrate_execution_cash.py"), "--database", str(path), *args]
    bootstrap = os.getenv("EXECUTION_TEST_OVERLAY_BOOTSTRAP")
    if bootstrap:
        code = (
            "import sys,runpy; sys.path.insert(0,"
            + repr(str(Path(bootstrap).parent))
            + "); from cash_overlay_bootstrap import configure; configure(); sys.argv="
            + repr(arguments)
            + "; runpy.run_path(sys.argv[0],run_name='__main__')"
        )
        invocation = [sys.executable, "-c", code]
    else:
        invocation = [sys.executable, *arguments]
    return subprocess.run(invocation, cwd=SOURCE, env=os.environ, text=True, capture_output=True)


def test_cli_inspects_without_mutation_then_applies_explicitly(database):
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    checked = run_cli(database)
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["status"] == "migration_required"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    applied = run_cli(database, "--apply")
    assert applied.returncode == 0, applied.stderr
    assert json.loads(applied.stdout)["applied"] is True
    assert schema.migrate(database)["status"] == "ready"


def test_cli_does_not_create_a_missing_database(tmp_path):
    missing = tmp_path / "missing.db"
    response = run_cli(missing, "--apply")
    assert response.returncode == 2
    assert json.loads(response.stdout)["status"] == "blocked"
    assert not missing.exists()


def cash_bundle(tmp_path, *, missing=None, change=None):
    path = execution_bundle(tmp_path)
    with zipfile.ZipFile(path) as archive:
        files = {
            name.removeprefix(PREFIX): archive.read(name)
            for name in archive.namelist()
            if not name.endswith("PACKAGE-MANIFEST.json")
        }
    for relative in (
        "app/api/v1/endpoints/execution.py",
        "app/api/v1/endpoints/execution_cash.py",
        "app/schemas/execution_cash.py",
        "app/db/models/execution_cash.py",
        "app/repositories/execution_cash.py",
        "app/services/execution_cash.py",
        "app/core/execution_cash_schema.py",
        "app/core/execution_cash_readiness.py",
        "app/db/migrations/execution_cash_20261025_v1.json",
        "scripts/migrate_execution_cash.py",
        "scripts/build_private_portable.py",
        "scripts/verify_portable_package.py",
    ):
        files["source/" + relative] = (SOURCE / relative).read_bytes()
    # Metadata generation needs only these immutable source/resources, never DB.
    metadata_root = tmp_path / "metadata-source"
    for name in (
        "app/core/account_registration_schema.py",
        "app/db/migrations/account_registration_guard_20261031_v1.json",
        "app/core/execution_schema.py",
        "app/core/execution_statement_schema.py",
        "app/core/execution_cash_schema.py",
        "app/core/execution_basis_schema.py",
        "app/core/execution_report_schema.py",
        "app/core/execution_equity_report_schema.py",
        "app/services/execution_equity.py",
        "app/schemas/execution_account_boundaries.py",
        "app/schemas/execution_report_inputs.py",
        "app/db/migrations/execution_report_inputs_20261026_v1.json",
        "app/db/migrations/execution_equity_reports_20261026_v1.json",
        "app/db/migrations/execution_basis_20261025_v1.json",
        "app/api/v1/endpoints/execution.py",
        "app/db/migrations/execution_journal_20261024_v1.json",
        "app/db/migrations/execution_statements_20261025_v1.json",
        "app/db/migrations/execution_cash_20261025_v1.json",
    ):
        target = metadata_root / "source" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(files["source/" + name])
    metadata = execution_metadata(metadata_root)
    if missing:
        del files[missing]
    if change == "metadata":
        del metadata["cash"]
    elif change == "authority":
        metadata["cash"]["order_execution_authority"] = "enabled"
    elif change == "resource":
        relative = "source/app/db/migrations/execution_cash_20261025_v1.json"
        files[relative] = b'{"version":"wrong"}'
        metadata["cash"]["resource_sha256"] = hashlib.sha256(files[relative]).hexdigest()
    manifest = dict(
        embeds_local_env=True,
        contains_secrets=True,
        execution=metadata,
        files={name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    )
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(PREFIX + name, data)
        archive.writestr(PREFIX + "PACKAGE-MANIFEST.json", json.dumps(manifest))
    return path


def test_complete_cash_package_fixture_is_accepted(tmp_path):
    result = verify(cash_bundle(tmp_path), extract=False)
    assert result["integrity"] == "pass"


@pytest.mark.parametrize(
    "missing",
    [
        "source/app/api/v1/endpoints/execution_cash.py",
        "source/app/schemas/execution_cash.py",
        "source/app/services/execution_cash.py",
        "source/app/repositories/execution_cash.py",
        "source/app/db/models/execution_cash.py",
        "source/app/core/execution_cash_readiness.py",
        "source/app/core/execution_cash_schema.py",
        "source/app/db/migrations/execution_cash_20261025_v1.json",
        "source/scripts/migrate_execution_cash.py",
    ],
)
def test_cash_package_needs_all_runtime_and_migration_dependencies(tmp_path, missing):
    result = verify(cash_bundle(tmp_path, missing=missing), extract=False)
    assert result["integrity"] == "fail: cash_resources_missing"
    assert result["extraction"] == "skipped"


@pytest.mark.parametrize(
    "change,reason",
    [
        ("metadata", "cash_metadata_missing"),
        ("authority", "cash_metadata_invalid"),
        ("resource", "cash_schema_resource_mismatch"),
    ],
)
def test_cash_package_rejects_omitted_metadata_and_rehashed_resource(tmp_path, change, reason):
    result = verify(cash_bundle(tmp_path, change=change), extract=False)
    assert result["integrity"] == "fail: " + reason
    assert result["extraction"] == "skipped"


@pytest.mark.asyncio
async def test_formal_application_post_and_read_use_new_router(cash, monkeypatch):
    manager, _, clock = cash
    monkeypatch.setattr(endpoint, "db_manager", manager)
    monkeypatch.setattr(endpoint, "clock", lambda: clock[0])
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="u", tenant_id="t", username="test", roles=["analyst"], is_active=True
    )
    path = "/api/v1/execution/cash-events"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://owned"
    ) as client:
        request = command().model_dump(mode="json")
        created = await client.post(path, json=request)
        assert created.status_code == 201, created.text
        loaded = await client.get(path + "/" + created.json()["fact_id"])
        assert loaded.status_code == 200 and loaded.json()["event"] == request["event"]
        assert loaded.headers["cache-control"] == "no-store"
