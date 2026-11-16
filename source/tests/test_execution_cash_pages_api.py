"""Candidate bounded pages and formal ASGI semantics; no app router registration."""

from datetime import timedelta

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import text
from test_execution_cash_journal import KEY, command, counts
from test_execution_cash_journal import cash as cash_fixture
from test_execution_cash_journal import journal as journal_fixture

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import execution_cash as endpoint
from app.services.execution_cash import CashJournalService

cash = cash_fixture
journal = journal_fixture
PATH = "/api/v1/execution/cash-events"


@pytest.mark.asyncio
async def test_page_fence_excludes_later_same_clock_insert_and_binds_account(cash):
    manager, service, clock = cash
    for index in range(3):
        await service.append(command(event_id=str(index)))
    first = await service.page("a", limit=1)
    assert first.next_cursor and len(first.items) == 1
    await service.append(command(event_id="late"))
    second = await service.page("a", cursor=first.next_cursor)
    assert len(second.items) == 2 and second.next_cursor is None
    assert len((await service.page("a")).items) == 4
    with pytest.raises(ValueError, match="cash_cursor_scope_mismatch"):
        await service.page("b", cursor=first.next_cursor)
    with pytest.raises(ValueError, match="cash_cursor_invalid"):
        await service.page("a", cursor=first.next_cursor + "0")
    restarted = CashJournalService(
        manager, "t", actor_id="u", cursor_key=KEY + b"x", clock=lambda: clock[0]
    )
    with pytest.raises(ValueError, match="cash_cursor_invalid"):
        await restarted.page("a", cursor=first.next_cursor)
    assert len((await restarted.page("a")).items) == 4


@pytest.mark.asyncio
async def test_effective_and_knowledge_cutoffs_are_independent(cash):
    _, service, clock = cash
    earlier = clock[0]
    await service.append(command())
    clock[0] += timedelta(hours=1)
    await service.append(command(event_id="late-knowledge"))
    page = await service.page("a", as_of=earlier, known_as_of=earlier)
    assert len(page.items) == 1
    assert len((await service.page("a", as_of=earlier)).items) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1, 1001, True, 1.0])
async def test_page_limit_rejects_bool_float_and_unbounded_input(cash, limit):
    _, service, _ = cash
    with pytest.raises(ValueError, match="cash_page_limit_invalid"):
        await service.page("a", limit=limit)


@pytest_asyncio.fixture
async def api(cash, monkeypatch):
    manager, _, clock = cash
    monkeypatch.setattr(endpoint, "db_manager", manager)
    monkeypatch.setattr(endpoint, "clock", lambda: clock[0])
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/api/v1/execution")
    user = [
        CurrentUser(user_id="u", tenant_id="t", username="test", roles=["analyst"], is_active=True)
    ]
    app.dependency_overrides[get_current_user] = lambda: user[0]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://owned"
    ) as client:
        yield client, manager, user


@pytest.mark.asyncio
async def test_api_created_duplicate_conflict_original_receipt_and_exact_read(api):
    client, manager, _ = api
    request = command().model_dump(mode="json")
    created = await client.post(PATH, json=request)
    assert created.status_code == 201
    first = created.json()
    assert created.headers["cache-control"] == "no-store"
    assert (await client.post(PATH, json=request)).json() == first
    assert (await client.get(PATH + "/import-receipts/" + request["request_id"])).json() == first
    stored = await client.get(PATH + "/" + first["fact_id"])
    assert stored.status_code == 200
    assert stored.json()["event"]["wallet_delta"] == "-0.123456789012345678"
    duplicate = await client.post(PATH, json=command().model_dump(mode="json"))
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "duplicate"
    conflict = await client.post(PATH, json=command(wallet_delta="-5").model_dump(mode="json"))
    assert conflict.status_code == 409 and conflict.json()["status"] == "conflict"
    assert await counts(manager) == (1, 1, 3)
    page = await client.get(PATH, params={"account_id": "a"})
    assert page.status_code == 200 and len(page.json()["items"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "trader", "analyst", "viewer"])
async def test_api_roles_and_tenant_scope(api, role):
    client, _, user = api
    user[0] = CurrentUser(user_id="u", tenant_id="t", username="t", roles=[role], is_active=True)
    response = await client.post(PATH, json=command().model_dump(mode="json"))
    assert response.status_code == (403 if role == "viewer" else 201)
    assert (await client.get(PATH, params={"account_id": "a"})).status_code == 200
    user[0] = CurrentUser(
        user_id="v", tenant_id="other", username="t", roles=[role], is_active=True
    )
    assert (await client.get(PATH, params={"account_id": "a"})).status_code == 404


@pytest.mark.asyncio
async def test_api_missing_migration_is_unavailable_without_ddl(api):
    client, manager, _ = api
    async with manager.writer_session() as session:
        await session.execute(text("DROP TABLE execution_cash_imports"))
    assert (await client.get(PATH, params={"account_id": "a"})).status_code == 503
    assert (await client.post(PATH, json=command().model_dump(mode="json"))).status_code == 503
    async with manager.session() as session:
        assert not (
            await session.execute(
                text("SELECT 1 FROM sqlite_master WHERE name='execution_cash_imports'")
            )
        ).all()


@pytest.mark.asyncio
async def test_api_bad_input_references_and_openapi_are_explicit(api):
    client, manager, _ = api
    assert (
        await client.post(PATH, json=command(fill_fact_id="unknown").model_dump(mode="json"))
    ).status_code == 404
    assert (await client.get(PATH, params={"account_id": "a", "cursor": "bad"})).status_code == 422
    assert await counts(manager) == (0, 0, 0)
    schema = (await client.get("/openapi.json")).json()
    assert PATH in schema["paths"]
    assert {"200", "201", "409", "422", "503"} <= set(schema["paths"][PATH]["post"]["responses"])
