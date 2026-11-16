"""Corrupted account registration receipts must not be served as fact."""

from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from test_execution_api import api as api

from app.core.account_registration_schema import resource
from app.db.models.eventing import EventStore


@pytest.mark.asyncio
async def test_registration_receipt_label_must_match_original_request(api):
    client, _, manager, _, _ = api
    registration = {
        "request_id": str(uuid4()),
        "label": "Original",
        "venue": "venue",
        "reporting_currency": "USDT",
    }
    created = await client.post("/api/v1/execution/accounts", json=registration)
    assert created.status_code == 201
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER account_registration_guard_no_update"))
        event = await session.scalar(
            select(EventStore).where(EventStore.event_type == "execution.account.registered.v1")
        )
        data = deepcopy(event.payload)
        data["receipt"]["account"]["label"] = "Different"
        event.payload = data
        await session.flush()
        await session.execute(text(resource()["triggers"]["account_registration_guard_no_update"]))
    repeated = await client.post("/api/v1/execution/accounts", json=registration)
    assert repeated.status_code == 503, repeated.text


@pytest.mark.asyncio
async def test_account_list_does_not_serve_corrupted_registration(api):
    client, _, manager, _, _ = api
    registration = {
        "request_id": str(uuid4()),
        "label": "Original",
        "venue": "venue",
        "reporting_currency": "USDT",
    }
    created = await client.post("/api/v1/execution/accounts", json=registration)
    assert created.status_code == 201
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER account_registration_guard_no_update"))
        event = await session.scalar(
            select(EventStore).where(EventStore.event_type == "execution.account.registered.v1")
        )
        data = deepcopy(event.payload)
        data["receipt"]["account"]["label"] = "Different"
        event.payload = data
        await session.flush()
        await session.execute(text(resource()["triggers"]["account_registration_guard_no_update"]))
    listed = await client.get("/api/v1/execution/accounts")
    assert listed.status_code == 503, listed.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["request_hash", "receipt_id", "receipt_time", "row_venue"])
async def test_registration_and_list_reject_retained_record_drift(api, kind):
    client, _, manager, _, _ = api
    registration = {
        "request_id": str(uuid4()),
        "label": "Original",
        "venue": "venue",
        "reporting_currency": "USDT",
    }
    assert (await client.post("/api/v1/execution/accounts", json=registration)).status_code == 201
    async with manager.writer_session() as session:
        event = await session.scalar(
            select(EventStore).where(EventStore.event_type == "execution.account.registered.v1")
        )
        if kind == "row_venue":
            from app.db.models.account import Account

            row = await session.get(Account, event.partition_key)
            row.venue = "different"
        else:
            await session.execute(text("DROP TRIGGER account_registration_guard_no_update"))
            data = deepcopy(event.payload)
            if kind == "request_hash":
                data["request_hash"] = "wrong"
            elif kind == "receipt_id":
                data["receipt"]["request_id"] = str(uuid4())
            else:
                data["receipt"]["account"]["registered_at"] = "2026-10-24T00:00:00Z"
            event.payload = data
            await session.flush()
            await session.execute(
                text(resource()["triggers"]["account_registration_guard_no_update"])
            )
    assert (await client.post("/api/v1/execution/accounts", json=registration)).status_code == 503
    assert (await client.get("/api/v1/execution/accounts")).status_code == 503


@pytest.mark.asyncio
async def test_missing_registration_does_not_hide_as_a_legacy_account(api):
    client, _, manager, _, _ = api
    registration = {
        "request_id": str(uuid4()),
        "label": "Original",
        "venue": "venue",
        "reporting_currency": "USDT",
    }
    assert (await client.post("/api/v1/execution/accounts", json=registration)).status_code == 201
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER account_registration_guard_no_delete"))
        event = await session.scalar(
            select(EventStore).where(EventStore.event_type == "execution.account.registered.v1")
        )
        await session.delete(event)
        await session.flush()
        await session.execute(text(resource()["triggers"]["account_registration_guard_no_delete"]))
    assert (await client.post("/api/v1/execution/accounts", json=registration)).status_code == 503
    assert (await client.get("/api/v1/execution/accounts")).status_code == 503
