"""Canonical ASGI journal API, roles, immutable receipts and pagination fences."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from test_execution_journal import command

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import execution
from app.core import account_registration_schema, execution_schema, sqlite_migrations
from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.account import Account
from app.db.models.core_entities import Tenant
from app.db.models.eventing import EventStore
from app.db.models.execution import FillFact, ImportReceipt
from app.db.models.instrument import Instrument
from app.main import create_app

T = datetime(2026, 10, 25, tzinfo=UTC)


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    path = tmp_path / "execution-api.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    assert execution_schema.migrate(path, apply=True)["status"] == "ready"
    assert account_registration_schema.migrate(path, apply=True)["status"] == "ready"
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{path}")
    manager = DatabaseManager()
    await manager.connect()
    async with manager.writer_session() as session:
        session.add_all([Tenant(tenant_id="t", name="t"), Tenant(tenant_id="other", name="other")])
    async with manager.writer_session() as session:
        session.add(Account(account_id="a", tenant_id="t", venue="venue", base_currency="USDT"))
        session.add(
            Instrument(
                instrument_id="btc",
                venue="venue",
                symbol="BTCUSDT",
                asset_class="PERP",
                base_ccy="BTC",
                quote_ccy="USDT",
                settle_ccy="USDT",
                tick_size=Decimal("0.1"),
                lot_size=Decimal("0.001"),
                contract_multiplier=Decimal("1"),
            )
        )
    clock = [T]
    monkeypatch.setattr(execution, "db_manager", manager)
    monkeypatch.setattr(execution, "clock", lambda: clock[0])
    app = create_app(enable_lifespan=False)
    user = [
        CurrentUser(user_id="u", tenant_id="t", username="test", roles=["analyst"], is_active=True)
    ]
    app.dependency_overrides[get_current_user] = lambda: user[0]
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, app, manager, clock, user
    finally:
        await manager.disconnect()


@pytest.mark.asyncio
async def test_accounts_and_fills_full_rest_cycle_keeps_original_actor_and_receipt(api):
    client, app, manager, clock, user = api
    registration = dict(
        request_id=str(uuid4()), label="Synthetic account", venue="venue", reporting_currency="USDT"
    )
    created = await client.post("/api/v1/execution/accounts", json=registration)
    assert created.status_code == 201, created.text
    account = created.json()["account"]
    assert created.json()["recorded_by"] == "u"
    assert created.json()["account"]["label"] == "Synthetic account"
    assert (
        await client.post("/api/v1/execution/accounts", json=registration)
    ).json() == created.json()
    payload = command(fill=dict(account_id=account["account_id"])).model_dump(mode="json")
    first = await client.post("/api/v1/execution/fills", json=payload)
    assert first.status_code == 201, first.text
    assert first.json()["recorded_by"] == "u"
    user[0] = CurrentUser(
        user_id="u2", tenant_id="t", username="other", roles=["analyst"], is_active=True
    )
    clock[0] += timedelta(seconds=1)
    assert (await client.post("/api/v1/execution/fills", json=payload)).json() == first.json()
    assert (
        await client.get("/api/v1/execution/import-receipts/" + payload["request_id"])
    ).json() == first.json()
    detail = await client.get("/api/v1/execution/fills/" + first.json()["fact_id"])
    assert detail.status_code == 200 and detail.json()["fill"]["price"] == "100"
    assert detail.json()["known_at"] == first.json()["fill_known_at"]
    assert isinstance(detail.json()["sequence"], int)
    listing = await client.get(
        "/api/v1/execution/fills", params=dict(account_id=account["account_id"])
    )
    assert listing.status_code == 200 and listing.json()["items"] == [detail.json()]
    assert listing.headers["cache-control"] == "no-store"
    accounts = (await client.get("/api/v1/execution/accounts")).json()["items"]
    assert any(row["label"] == "Synthetic account" for row in accounts)
    async with manager.session() as session:
        assert await session.scalar(select(func.count()).select_from(FillFact)) == 1
        assert await session.scalar(select(func.count()).select_from(ImportReceipt)) == 1
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == "execution.account.registered.v1")
            )
            == 1
        )
    paths = app.openapi()["paths"]
    assert "/api/v1/execution/accounts" in paths and "/api/v1/execution/fills" in paths
    assert paths["/api/v1/execution/fills"]["post"]["responses"]["409"]["content"][
        "application/json"
    ]["schema"]["$ref"].endswith("/FillReceipt")


@pytest.mark.asyncio
async def test_fill_conflict_commits_audit_but_preserves_financial_fact(api):
    client, _, manager, _, _ = api
    payload = command().model_dump(mode="json")
    original = await client.post("/api/v1/execution/fills", json=payload)
    conflict = command(fill=dict(price="101")).model_dump(mode="json")
    rejected = await client.post("/api/v1/execution/fills", json=conflict)
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["error_code"] == "ledger_fill_identity_conflict"
    assert (
        await client.get("/api/v1/execution/import-receipts/" + conflict["request_id"])
    ).json() == rejected.json()
    assert (await client.get("/api/v1/execution/fills/" + original.json()["fact_id"])).json()[
        "fill"
    ]["price"] == "100"
    async with manager.session() as session:
        assert await session.scalar(select(func.count()).select_from(FillFact)) == 1
        assert await session.scalar(select(func.count()).select_from(ImportReceipt)) == 2


@pytest.mark.asyncio
async def test_cursor_freezes_publication_sequence_even_when_ingestion_clock_is_equal(api):
    client, _, _, _, _ = api
    for i in range(3):
        response = await client.post(
            "/api/v1/execution/fills",
            json=command(fill=dict(fill_id=str(i))).model_dump(mode="json"),
        )
        assert response.status_code == 201
    first = (
        await client.get("/api/v1/execution/fills", params=dict(account_id="a", limit=1))
    ).json()
    assert first["next_cursor"]
    await client.post(
        "/api/v1/execution/fills",
        json=command(fill=dict(fill_id="later-same-clock")).model_dump(mode="json"),
    )
    rest = (
        await client.get(
            "/api/v1/execution/fills", params=dict(account_id="a", cursor=first["next_cursor"])
        )
    ).json()
    assert len(rest["items"]) == 2
    assert "later-same-clock" not in {row["fill"]["fill_id"] for row in rest["items"]}
    fresh = (await client.get("/api/v1/execution/fills", params=dict(account_id="a"))).json()
    assert len(fresh["items"]) == 4
    bad = await client.get(
        "/api/v1/execution/fills", params=dict(account_id="foreign", cursor=first["next_cursor"])
    )
    assert bad.status_code == 422 and bad.json()["detail"] == "ledger_history_cursor_invalid"
    assert (
        await client.get("/api/v1/execution/fills", params=dict(account_id="a", cursor="invalid!"))
    ).status_code == 422


@pytest.mark.asyncio
async def test_roles_and_tenant_boundaries_never_expose_or_create_foreign_data(api):
    client, _, _, _, user = api
    payload = command().model_dump(mode="json")
    created = (await client.post("/api/v1/execution/fills", json=payload)).json()
    user[0] = CurrentUser(
        user_id="v", tenant_id="t", username="v", roles=["viewer"], is_active=True
    )
    assert (
        await client.get("/api/v1/execution/fills", params=dict(account_id="a"))
    ).status_code == 200
    assert (await client.post("/api/v1/execution/fills", json=payload)).status_code == 403
    assert (
        await client.post(
            "/api/v1/execution/accounts",
            json=dict(request_id=str(uuid4()), label="x", venue="v", reporting_currency="USDT"),
        )
    ).status_code == 403
    user[0] = CurrentUser(
        user_id="f", tenant_id="other", username="f", roles=["analyst"], is_active=True
    )
    assert (await client.get("/api/v1/execution/accounts")).json()["items"] == []
    assert (
        await client.get("/api/v1/execution/fills", params=dict(account_id="a"))
    ).status_code == 404
    assert (await client.get("/api/v1/execution/fills/" + created["fact_id"])).status_code == 404
    assert (
        await client.get("/api/v1/execution/import-receipts/" + payload["request_id"])
    ).status_code == 404
    assert (await client.post("/api/v1/execution/fills", json=payload)).status_code == 404


@pytest.mark.asyncio
async def test_bad_amounts_future_cutoffs_and_request_conflicts_are_explicit(api):
    client, _, _, clock, _ = api
    payload = command().model_dump(mode="json")
    payload["fill"]["price"] = 100.25
    assert (await client.post("/api/v1/execution/fills", json=payload)).status_code == 422
    assert (
        await client.get(
            "/api/v1/execution/fills",
            params=dict(account_id="a", as_of=(clock[0] + timedelta(seconds=1)).isoformat()),
        )
    ).status_code == 422
    payload = command().model_dump(mode="json")
    assert (await client.post("/api/v1/execution/fills", json=payload)).status_code == 201
    payload["fill"]["price"] = "101"
    rejected = await client.post("/api/v1/execution/fills", json=payload)
    assert (
        rejected.status_code == 409
        and rejected.json()["detail"] == "ledger_request_identity_conflict"
    )


@pytest.mark.asyncio
async def test_schema_drift_get_does_not_repair_or_publish(api):
    client, _, manager, _, _ = api
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER execution_fill_facts_no_update"))
    result = await client.get("/api/v1/execution/fills", params=dict(account_id="a"))
    assert result.status_code == 503 and result.json()["detail"] == "ledger_schema_drift"
    async with manager.session() as session:
        assert (
            await session.execute(
                text("SELECT name FROM sqlite_master WHERE name='execution_fill_facts_no_update'")
            )
        ).first() is None
        assert await session.scalar(select(func.count()).select_from(FillFact)) == 0


@pytest.mark.asyncio
async def test_account_registration_concurrent_retries_and_changed_request_conflict(api):
    import asyncio

    client, _, manager, _, _ = api
    registration = dict(
        request_id=str(uuid4()), label="One account", venue="venue", reporting_currency="USDT"
    )
    results = await asyncio.gather(
        *(client.post("/api/v1/execution/accounts", json=registration) for _ in range(8))
    )
    assert all(result.status_code == 201 for result in results)
    assert all(result.json() == results[0].json() for result in results)
    changed = {**registration, "label": "Different account"}
    rejected = await client.post("/api/v1/execution/accounts", json=changed)
    assert (
        rejected.status_code == 409
        and rejected.json()["detail"] == "ledger_request_identity_conflict"
    )
    async with manager.session() as session:
        assert await session.scalar(select(func.count()).select_from(Account)) == 2
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == "execution.account.registered.v1")
            )
            == 1
        )


@pytest.mark.asyncio
async def test_empty_schema_read_is_explicit_and_never_installs_tables(api):
    client, _, manager, _, _ = api
    async with manager.writer_session() as session:
        for table in (
            "execution_fill_evidence",
            "execution_import_receipts",
            "execution_fill_facts",
            "execution_specification_facts",
            "execution_schema_migrations",
        ):
            await session.execute(text("DROP TABLE " + table))
    result = await client.get("/api/v1/execution/fills", params=dict(account_id="a"))
    assert result.status_code == 503 and result.json()["detail"] == "ledger_schema_uninitialized"
    async with manager.session() as session:
        assert (
            await session.execute(
                text("SELECT name FROM sqlite_master WHERE name LIKE 'execution_%'")
            )
        ).all() == []


@pytest.mark.asyncio
async def test_openapi_amount_contract_excludes_float_and_accounts_are_paginated(api):
    client, app, _, _, _ = api
    document = app.openapi()
    request = document["paths"]["/api/v1/execution/fills"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["$ref"].rsplit("/", 1)[-1]
    fill = document["components"]["schemas"][request]["properties"]["fill"]["$ref"].rsplit("/", 1)[
        -1
    ]
    schema = document["components"]["schemas"][fill]["properties"]["price"]
    assert {item["type"] for item in schema["anyOf"]} == {"string", "integer"}
    for i in range(3):
        response = await client.post(
            "/api/v1/execution/accounts",
            json=dict(
                request_id=str(uuid4()),
                label=f"Account {i}",
                venue="venue",
                reporting_currency="USDT",
            ),
        )
        assert response.status_code == 201
    first = (await client.get("/api/v1/execution/accounts", params=dict(limit=2))).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    rest = (
        await client.get("/api/v1/execution/accounts", params=dict(cursor=first["next_cursor"]))
    ).json()
    assert len(rest["items"]) == 2 and not rest["next_cursor"]
    assert {row["account_id"] for row in first["items"]}.isdisjoint(
        row["account_id"] for row in rest["items"]
    )
