"""Formal ASGI paths, roles, receipts, cutoffs and storage failures."""

from datetime import timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from test_execution_statement_journal import command, counts
from test_execution_statement_journal import journal as journal_fixture

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import execution_statements as endpoint
from app.db.models.execution_statement import StatementBase
from app.main import create_app
from app.services.execution_statement import StatementJournalService

journal = journal_fixture
PATH = "/api/v1/execution/statement-observations"


@pytest_asyncio.fixture
async def api(journal, monkeypatch):
    manager, service, clock = journal
    monkeypatch.setattr(endpoint, "db_manager", manager)
    monkeypatch.setattr(endpoint, "clock", lambda: clock[0])
    app = create_app(enable_lifespan=False)
    user = [
        CurrentUser(user_id="u", tenant_id="t", username="test", roles=["analyst"], is_active=True)
    ]
    app.dependency_overrides[get_current_user] = lambda: user[0]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, app, manager, service, clock, user


@pytest.mark.asyncio
async def test_rest_roundtrip_preserves_exact_rows_receipts_and_original_actor(api):
    client, _, manager, _, clock, user = api
    request = command(numbers=(3, 4)).model_dump(mode="json")
    first = await client.post(PATH, json=request)
    assert first.status_code == 201, first.text
    assert first.headers["cache-control"] == "no-store"
    receipt = first.json()
    assert receipt["created_count"] == 2 and receipt["source_validation"] == "importer_asserted"
    user[0] = CurrentUser(
        user_id="u2", tenant_id="t", username="second", roles=["analyst"], is_active=True
    )
    clock[0] += timedelta(hours=1)
    assert (await client.post(PATH, json=request)).json() == receipt
    loaded = await client.get(PATH + "/import-receipts/" + request["request_id"])
    assert loaded.json() == receipt
    row = await client.get(PATH + "/" + receipt["fact_ids"][0])
    assert row.status_code == 200
    assert row.json()["row"] == request["rows"][0]
    assert row.json()["known_at"] == receipt["accepted_at"]
    assert row.json()["recorded_by"] == "u"
    assert row.json()["row"]["quantity_reported"] == "1.000000000000000001"
    page = await client.get(PATH, params={"account_id": "a", "limit": 1})
    assert page.status_code == 200 and len(page.json()["items"]) == 1
    second = await client.get(
        PATH, params={"account_id": "a", "cursor": page.json()["next_cursor"]}
    )
    assert len(second.json()["items"]) == 1 and second.json()["next_cursor"] is None
    assert await counts(manager) == (1, 1, 2, 1)


@pytest.mark.asyncio
async def test_new_duplicate_request_and_atomic_conflict_have_distinct_http_results(api):
    client, _, manager, *_ = api
    assert (await client.post(PATH, json=command().model_dump(mode="json"))).status_code == 201
    duplicate = await client.post(PATH, json=command().model_dump(mode="json"))
    assert duplicate.status_code == 200 and duplicate.json()["duplicate_count"] == 1
    payload = command(numbers=(3, 4)).model_dump(mode="json")
    payload["rows"][0]["fee_reported"] = "-0.123"
    conflict = await client.post(PATH, json=payload)
    assert conflict.status_code == 409
    assert conflict.json()["status"] == "conflict"
    assert conflict.json()["created_count"] == 0
    assert (
        await client.get(PATH + "/import-receipts/" + payload["request_id"])
    ).json() == conflict.json()
    assert await counts(manager) == (1, 1, 1, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "trader", "analyst", "viewer"])
async def test_roles_separate_reading_from_import(api, role):
    client, _, manager, _, _, user = api
    user[0] = CurrentUser(user_id="u", tenant_id="t", username="test", roles=[role], is_active=True)
    response = await client.post(PATH, json=command().model_dump(mode="json"))
    assert response.status_code == (403 if role == "viewer" else 201)
    assert (await client.get(PATH, params={"account_id": "a"})).status_code == 200
    assert (await counts(manager))[2] == (0 if role == "viewer" else 1)


@pytest.mark.asyncio
async def test_tenant_scope_cannot_be_overridden_by_account_or_fact_ids(api):
    client, _, manager, _, _, user = api
    request = command().model_dump(mode="json")
    first = (await client.post(PATH, json=request)).json()
    user[0] = CurrentUser(
        user_id="v", tenant_id="other", username="test", roles=["analyst"], is_active=True
    )
    assert (await client.get(PATH, params={"account_id": "a"})).status_code == 404
    assert (await client.get(PATH + "/" + first["fact_ids"][0])).status_code == 404
    assert (await client.get(PATH + "/import-receipts/" + request["request_id"])).status_code == 404
    assert (await client.post(PATH, json=request)).status_code == 404
    assert await counts(manager) == (1, 1, 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["float", "future", "extra", "duplicate_line"])
async def test_bad_input_never_changes_storage(api, bad):
    client, _, manager, _, clock, _ = api
    payload = command().model_dump(mode="json")
    if bad == "float":
        payload["rows"][0]["quantity_reported"] = 1.5
    elif bad == "future":
        payload["rows"][0]["known_at"] = (clock[0] + timedelta(hours=1)).isoformat()
    elif bad == "extra":
        payload["known_at"] = clock[0].isoformat()
    else:
        payload["rows"].append(payload["rows"][0])
    result = await client.post(PATH, json=payload)
    assert result.status_code == 422, result.text
    assert await counts(manager) == (0, 0, 0, 0)


@pytest.mark.asyncio
async def test_request_id_conflict_and_bad_cursor_are_not_server_errors(api):
    client, _, _, _, _, _ = api
    request = command(numbers=(3, 4))
    assert (await client.post(PATH, json=request.model_dump(mode="json"))).status_code == 201
    changed = command(numbers=(5,), request_id=request.request_id)
    assert (await client.post(PATH, json=changed.model_dump(mode="json"))).status_code == 409
    invalid = await client.get(PATH, params={"account_id": "a", "cursor": "not-a-cursor"})
    assert invalid.status_code == 422 and invalid.json()["detail"] == "statement_cursor_invalid"


@pytest.mark.asyncio
async def test_storage_error_rolls_back_and_does_not_log_financial_parameters(
    api, monkeypatch, caplog
):
    client, _, manager, *_ = api

    async def unavailable(*args):
        raise OperationalError("private_sql", {}, Exception("private_financial_parameter"))

    monkeypatch.setattr(StatementJournalService, "_append_batch", unavailable)
    response = await client.post(PATH, json=command().model_dump(mode="json"))
    assert response.status_code == 503
    assert response.json()["detail"] == "statement_storage_unavailable"
    assert response.headers["cache-control"] == "no-store"
    assert "statement storage unavailable" in caplog.text
    assert "private_financial_parameter" not in caplog.text
    assert await counts(manager) == (0, 0, 0, 0)


@pytest.mark.asyncio
async def test_missing_schema_returns_503_without_creating_tables(api):
    client, _, manager, *_ = api
    async with manager.writer_session() as session:
        connection = await session.connection()
        await connection.run_sync(StatementBase.metadata.drop_all)
        await session.execute(text("DROP TABLE execution_statement_schema_migrations"))
    for response in [
        await client.get(PATH, params={"account_id": "a"}),
        await client.post(PATH, json=command().model_dump(mode="json")),
    ]:
        assert response.status_code == 503
        assert response.json()["detail"] == "statement_schema_uninitialized"
    async with manager.session() as session:
        assert (
            await session.execute(
                text("SELECT name FROM sqlite_master WHERE name LIKE 'execution_statement_%'")
            )
        ).all() == []


@pytest.mark.asyncio
async def test_restarting_cursor_scope_requires_first_page_but_keeps_facts(api, monkeypatch):
    client, _, manager, *_ = api
    await client.post(PATH, json=command(numbers=(3, 4)).model_dump(mode="json"))
    page = (await client.get(PATH, params={"account_id": "a", "limit": 1})).json()
    monkeypatch.setattr(endpoint, "_cursor_key", b"new-process-cursor-key-test-only-123")
    expired = await client.get(PATH, params={"account_id": "a", "cursor": page["next_cursor"]})
    assert expired.status_code == 422
    assert len((await client.get(PATH, params={"account_id": "a"})).json()["items"]) == 2
    assert (await counts(manager))[2] == 2


@pytest.mark.asyncio
async def test_openapi_publishes_typed_routes_and_exact_decimal_request_contract(api):
    client, *_ = api
    spec = (await client.get("/openapi.json")).json()
    assert set(spec["paths"][PATH]) == {"get", "post"}
    assert PATH + "/{fact_id}" in spec["paths"]
    assert PATH + "/import-receipts/{request_id}" in spec["paths"]
    assert "503" in spec["paths"][PATH]["get"]["responses"]
    schemas = spec["components"]["schemas"]
    batch = schemas["StatementBatchImport"]
    row_key = batch["properties"]["rows"]["items"]["$ref"].rsplit("/", 1)[1]
    numeric = schemas[row_key]["properties"]["fee_reported"]
    assert {part["type"] for part in numeric["anyOf"]} == {"string", "integer"}
    assert batch["properties"]["rows"]["maxItems"] == 1000
    assert "StatementAPIError" in schemas
