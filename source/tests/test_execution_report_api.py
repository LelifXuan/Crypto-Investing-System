"""Real default routing, roles, persistence and explicit schema availability."""

from dataclasses import replace

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from test_execution_report_contracts import command, fx
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import counts
from test_execution_report_journal import journal as journal_fixture

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import execution_report_inputs as endpoint
from app.main import create_app

journal = journal_fixture
PATH = "/api/v1/execution/report-inputs"
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def api(journal, monkeypatch):
    manager, _, clock, _ = journal
    monkeypatch.setattr(endpoint, "db_manager", manager)
    monkeypatch.setattr(endpoint, "clock", lambda: clock[0])
    app = create_app(enable_lifespan=False)
    users = [
        CurrentUser(
            user_id="actor", tenant_id="t", username="synthetic", roles=["analyst"], is_active=True
        )
    ]
    app.dependency_overrides[get_current_user] = lambda: users[0]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://owned"
    ) as client:
        yield client, manager, users, app


async def test_default_router_roundtrip_receipt_and_openapi_contract(api):
    client, _, _, app = api
    paths = app.openapi()["paths"]
    assert PATH in paths and PATH + "/{fact_id}" in paths
    request = command().model_dump(mode="json")
    first = await client.post(PATH, json=request)
    assert first.status_code == 201 and first.headers["cache-control"] == "no-store"
    result = first.json()
    retry = await client.post(PATH, json=request)
    assert retry.status_code == 201 and retry.json() == result
    # The replay preserves its original receipt including 'created'; a newly
    # keyed identical input receives an explicit duplicate response.
    duplicate = await client.post(PATH, json=command().model_dump(mode="json"))
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "duplicate"
    detail = await client.get(PATH + "/" + result["fact_id"])
    assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
    assert detail.json()["known_at"] == result["accepted_at"]
    assert detail.json()["source_validation"] == "importer_asserted"
    assert (await client.get(PATH + "/import-receipts/" + request["request_id"])).json() == result
    page = await client.get(PATH, params={"account_id": "a"})
    assert page.status_code == 200 and len(page.json()["items"]) == 1
    conflict = await client.post(
        PATH, json=command(fx(reporting_units_per_native="1.2")).model_dump(mode="json")
    )
    assert conflict.status_code == 409 and conflict.json()["status"] == "conflict"


@pytest.mark.parametrize("role", ["admin", "trader", "analyst", "viewer", "none"])
async def test_roles_do_not_allow_reader_to_mint_assertions(api, role):
    client, _, users, _ = api
    users[0] = replace(users[0], roles=[] if role == "none" else [role])
    post = await client.post(PATH, json=command().model_dump(mode="json"))
    assert post.status_code == (403 if role in {"viewer", "none"} else 201)
    assert (await client.get(PATH, params={"account_id": "a"})).status_code == (
        403 if role == "none" else 200
    )


async def test_other_tenant_cannot_read_fact_receipt_or_account_list(api):
    client, _, users, _ = api
    request = command().model_dump(mode="json")
    result = (await client.post(PATH, json=request)).json()
    users[0] = replace(users[0], tenant_id="other", user_id="other")
    for route in (
        PATH + "/" + result["fact_id"],
        PATH + "/import-receipts/" + request["request_id"],
        PATH + "?account_id=a",
    ):
        response = await client.get(route)
        assert response.status_code == 404


@pytest.mark.parametrize(
    "extra", [{"known_at": "2020-01-01T00:00:00Z"}, {"recorded_by": "forged"}, {"verified": True}]
)
async def test_client_cannot_choose_knowledge_clock_actor_or_verification(api, extra):
    client, manager, _, _ = api
    request = command().model_dump(mode="json")
    request["fact"].update(extra)
    assert (await client.post(PATH, json=request)).status_code == 422
    assert await counts(manager) == (0, 0, 0, 0)


@pytest.mark.parametrize(
    "params",
    [
        {"cursor": "bad"},
        {"limit": 0},
        {"limit": 21},
        {"as_of": "2026-10-26T00:00:00+08:00"},
        {"known_as_of": "2100-01-01T00:00:00Z"},
    ],
)
async def test_invalid_history_scope_is_not_an_empty_success(api, params):
    client, _, _, _ = api
    assert (await client.get(PATH, params={"account_id": "a", **params})).status_code == 422


async def test_missing_trigger_is_availability_failure_without_automatic_repair(api):
    client, manager, _, _ = api
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER execution_report_input_facts_no_update"))
    response = await client.get(PATH, params={"account_id": "a"})
    assert response.status_code == 503 and response.json()["detail"] == "report_input_schema_drift"
    assert response.headers["cache-control"] == "no-store"
    async with manager.session() as session:
        assert (
            await session.scalar(
                text(
                    "SELECT count(*) FROM sqlite_master "
                    "WHERE name='execution_report_input_facts_no_update'"
                )
            )
            == 0
        )
