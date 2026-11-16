"""Default router in the formal application with owned databases only."""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from test_execution_basis_contracts import command, coverage, position, wallet
from test_execution_basis_journal import counts
from test_execution_basis_journal import journal as journal_fixture

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import execution_basis as endpoint
from app.core import execution_basis_readiness as basis_readiness
from app.core import execution_basis_schema as schema
from app.core import execution_schema, sqlite_migrations
from app.main import create_app

journal = journal_fixture
PATH = "/api/v1/execution/basis-facts"


@pytest_asyncio.fixture
async def api(journal, monkeypatch):
    manager, _, clock = journal
    monkeypatch.setattr(endpoint, "db_manager", manager)
    monkeypatch.setattr(endpoint, "clock", lambda: clock[0])
    app = create_app(enable_lifespan=False)
    user = [
        CurrentUser(
            user_id="actor", tenant_id="t", username="synthetic", roles=["analyst"], is_active=True
        )
    ]
    app.dependency_overrides[get_current_user] = lambda: user[0]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://owned"
    ) as client:
        yield client, manager, user, app


@pytest.mark.asyncio
@pytest.mark.parametrize("factory", [wallet, position])
async def test_formal_app_roundtrip_origin_and_original_receipt(api, factory):
    client, manager, _, _ = api
    request = command(factory()).model_dump(mode="json")
    response = await client.post(PATH, json=request)
    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    first = response.json()
    assert (await client.post(PATH, json=request)).json() == first
    stored = await client.get(PATH + "/" + first["fact_id"])
    assert stored.status_code == 200 and stored.headers["cache-control"] == "no-store"
    assert stored.json()["origin_request_id"] == request["request_id"]
    assert stored.json()["origin_evidence"] == request["evidence"]
    assert stored.json()["source_validation"] == "importer_asserted"
    receipt = await client.get(PATH + "/import-receipts/" + request["request_id"])
    assert receipt.status_code == 200 and receipt.json() == first
    duplicate = await client.post(PATH, json=command(factory()).model_dump(mode="json"))
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "duplicate"
    conflict_fact = factory()
    conflict_fact["source"] = request["fact"]["source"]
    if factory is wallet:
        conflict_fact["complete_currency_set"] = False
    else:
        conflict_fact["lots"] = []
    conflict = await client.post(PATH, json=command(conflict_fact).model_dump(mode="json"))
    assert conflict.status_code == 409
    page = await client.get(PATH, params={"account_id": "a"})
    assert page.status_code == 200 and len(page.json()["items"]) == 1
    assert await counts(manager) == ((1, 0, 0, 1, 3) if factory is wallet else (1, 0, 2, 1, 3))


@pytest.mark.asyncio
async def test_coverage_route_requires_real_spec_registration_and_distinct_scope(api):
    client, _, _, _ = api
    assert (
        await client.post(PATH, json=command(coverage()).model_dump(mode="json"))
    ).status_code == 404
    assert (
        await client.post(PATH, json=command(position(lots=[])).model_dump(mode="json"))
    ).status_code == 201
    assert (
        await client.post(PATH, json=command(coverage()).model_dump(mode="json"))
    ).status_code == 201
    cash = coverage(coverage_id="cash-scope", stream="CASH", spec_id=None, currency="USDT")
    assert (await client.post(PATH, json=command(cash).model_dump(mode="json"))).status_code == 201
    page = (await client.get(PATH, params={"account_id": "a"})).json()
    assert {item["fact"]["kind"] for item in page["items"]} == {
        "POSITION_OPENING",
        "COVERAGE_DECLARATION",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "trader", "analyst", "viewer", "none"])
async def test_roles_and_authenticated_tenant_scope(api, role):
    client, _, user, _ = api
    user[0] = CurrentUser(
        user_id="actor",
        tenant_id="t",
        username="synthetic",
        roles=[] if role == "none" else [role],
        is_active=True,
    )
    status = (await client.post(PATH, json=command(wallet()).model_dump(mode="json"))).status_code
    assert status == (403 if role in {"viewer", "none"} else 201)
    assert (await client.get(PATH, params={"account_id": "a"})).status_code == (
        403 if role == "none" else 200
    )
    if role == "none":
        return
    user[0] = CurrentUser(
        user_id="other", tenant_id="other", username="other", roles=[role], is_active=True
    )
    assert (await client.get(PATH, params={"account_id": "a"})).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"known_at": "2026-10-25T00:00:00Z"},
        {"recorded_by": "fake"},
        {"tenant_id": "other"},
        {"source_validation": "verified"},
    ],
)
async def test_importer_cannot_choose_clock_actor_tenant_or_verification(api, extra):
    client, manager, _, _ = api
    request = command(wallet()).model_dump(mode="json")
    request["fact"].update(extra)
    assert (await client.post(PATH, json=request)).status_code == 422
    assert await counts(manager) == (0, 0, 0, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"cursor": "bad"},
        {"limit": 0},
        {"limit": 101},
        {"limit": "true"},
        {"as_of": "2026-10-25T08:00:00+08:00"},
        {"known_as_of": "2100-01-01T00:00:00Z"},
    ],
)
async def test_api_query_validation_does_not_return_empty_success(api, params):
    client, _, _, _ = api
    response = await client.get(PATH, params={"account_id": "a", **params})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_bad_request_uuid_conflicts_without_new_fact(api):
    client, manager, _, _ = api
    request = command(wallet()).model_dump(mode="json")
    assert (await client.post(PATH, json=request)).status_code == 201
    request["fact"]["basis_id"] = "different"
    response = await client.post(PATH, json=request)
    assert response.status_code == 409 and response.headers["cache-control"] == "no-store"
    assert await counts(manager) == (1, 0, 0, 1, 1)


@pytest.mark.asyncio
async def test_schema_drift_is_503_and_get_does_not_repair(api):
    client, manager, _, _ = api
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER execution_basis_facts_no_update"))
    response = await client.get(PATH, params={"account_id": "a"})
    assert response.status_code == 503 and response.json()["detail"] == "basis_schema_drift"
    assert response.headers["cache-control"] == "no-store"
    async with manager.session() as session:
        assert not (
            await session.execute(
                text("SELECT 1 FROM sqlite_master WHERE name='execution_basis_facts_no_update'")
            )
        ).all()


@pytest.mark.asyncio
async def test_storage_error_response_and_log_do_not_contain_sql_parameters(
    api, monkeypatch, caplog
):
    client, _, _, app = api
    marker = "synthetic-private-value-must-not-appear"

    class Broken:
        async def page(self, *_, **__):
            raise OperationalError("synthetic SQL", {"value": marker}, RuntimeError(marker))

    app.dependency_overrides[endpoint.basis_journal] = lambda: Broken()
    caplog.set_level(logging.WARNING, logger="app.api.v1.endpoints.execution_basis")
    response = await client.get(PATH, params={"account_id": "a"})
    assert response.status_code == 503 and marker not in response.text + caplog.text
    assert "OperationalError" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_type", [ValueError, FileNotFoundError, __import__("sqlite3").OperationalError]
)
async def test_resource_failures_are_explicit_availability_not_unhandled_500(
    api, monkeypatch, caplog, error_type
):
    client, _, _, _ = api
    marker = "synthetic-resource-detail-must-not-appear"

    def fail():
        raise error_type(marker)

    monkeypatch.setattr(basis_readiness, "expected_objects", fail)
    caplog.set_level(logging.WARNING, logger="basis_readiness")
    response = await client.get(PATH, params={"account_id": "a"})
    assert response.status_code == 503
    assert response.json()["detail"] == "basis_schema_resource_unavailable"
    assert marker not in response.text + caplog.text


@pytest.mark.asyncio
async def test_openapi_declares_all_routes_errors_and_bounded_kind_discriminator(api):
    _, _, _, app = api
    spec = app.openapi()
    assert "/api/v1/execution/fills" in spec["paths"]
    assert "/api/v1/execution/cash-events" in spec["paths"]
    post = spec["paths"][PATH]["post"]
    assert {"200", "201", "409", "422", "503"} <= post["responses"].keys()
    assert PATH + "/import-receipts/{request_id}" in spec["paths"]
    assert PATH + "/{fact_id}" in spec["paths"]
    value = spec["components"]["schemas"]["BasisImport"]["properties"]["fact"]
    assert value["discriminator"]["propertyName"] == "kind"


def cli(path, *args):
    return subprocess.run(
        [
            sys.executable,
            str((Path(__file__).resolve().parents[1] / "scripts/migrate_execution_basis.py")),
            "--database",
            str(path),
            *args,
        ],
        env=os.environ,
        text=True,
        capture_output=True,
    )


def test_explicit_cli_inspect_is_read_only_then_apply_is_noop_safe(tmp_path):
    import hashlib

    path = tmp_path / "owned-basis.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    execution_schema.migrate(path, apply=True)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    inspected = cli(path)
    assert inspected.returncode == 0, inspected.stderr
    assert json.loads(inspected.stdout)["status"] == "migration_required"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    applied = cli(path, "--apply")
    assert applied.returncode == 0, applied.stderr
    assert json.loads(applied.stdout)["applied"] is True
    assert json.loads(cli(path, "--apply").stdout)["applied"] is False
    assert schema.migrate(path)["status"] == "ready"


def test_cli_does_not_create_a_missing_database(tmp_path):
    path = tmp_path / "missing.db"
    result = cli(path, "--apply")
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "blocked"
    assert not path.exists()
