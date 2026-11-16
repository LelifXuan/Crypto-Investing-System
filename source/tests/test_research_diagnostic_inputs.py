"""The selector index reads scalar references only and preserves missing markets."""

import re
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from test_research_diagnostic_execution import context as execution_context
from test_research_diagnostic_execution import counts
from test_research_strategy_sources import END, READ, publish

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_diagnostic_inputs import make_diagnostic_input_router
from app.services.research_diagnostic_inputs import diagnostic_input_index


@pytest.fixture
async def context(tmp_path):
    async with asynccontextmanager(execution_context.__wrapped__)(tmp_path) as value:
        yield value


def test_canonical_input_index_is_typed_and_has_no_refresh_operation():
    from app.main import app

    paths = app.openapi()["paths"]
    index = paths["/api/v1/research/historical-diagnostic-inputs"]
    assert set(index) == {"get"}
    assert index["get"]["responses"]["200"]["content"]["application/json"]["schema"][
        "$ref"
    ].endswith("DiagnosticInputIndex")


async def test_index_retains_all_sixteen_scopes_and_does_not_fetch_replay_or_write(
    context, monkeypatch
):
    pub, _registry, domain, _reader, _clock = context
    roots = [await publish(pub, tf, count=40) for tf in ("4h", "1d")]
    before = await counts(pub)
    statements, parameters = [], []

    def statement(_conn, _cursor, sql, _params, _ctx, _many):
        if sql.lstrip().upper().startswith("SELECT"):
            statements.append(sql)
            parameters.append(_params)

    connection = pub.database.session_factory.kw["bind"].sync_engine
    event.listen(connection, "before_cursor_execute", statement)

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("index must never rebuild or fetch inputs")

    monkeypatch.setattr(pub, "history", forbidden)
    monkeypatch.setattr(pub, "read", forbidden)
    try:
        value = await diagnostic_input_index(pub, now=READ)
    finally:
        event.remove(connection, "before_cursor_execute", statement)
    assert len(value.items) == 16 and sum(v.status == "published" for v in value.items) == 2
    assert {v.snapshot_id for v in value.items if v.status == "published"} == {
        v.snapshot_id for v in roots
    }
    assert all(
        v.snapshot_id is None and v.closed_bars is None
        for v in value.items
        if v.status == "unavailable"
    )
    async with pub.database.session_factory.kw["bind"].connect() as raw:
        plan = (
            await raw.exec_driver_sql("EXPLAIN QUERY PLAN " + statements[0], parameters[0])
        ).all()
    assert any(
        "SEARCH" in str(row) and "ix_research_event_partition_known" in str(row) for row in plan
    ), plan
    assert len(statements) == 16 and all("JSON_EXTRACT" in sql for sql in statements)
    assert all(
        not re.search(r"(?:SELECT|,)\s+event_store\.payload\s*(?:,|FROM|AS)", sql)
        for sql in statements
    )
    assert await counts(pub) == before and not domain.jobs._jobs


async def test_index_does_not_leak_not_yet_known_publications(context):
    pub, _registry, _domain, _reader, _clock = context
    await publish(pub, "4h", count=40)
    value = await diagnostic_input_index(pub, now=END)
    assert all(v.status == "unavailable" for v in value.items)


async def test_index_endpoint_is_typed_read_only_and_allows_viewers(context):
    pub, _registry, _domain, _reader, _clock = context

    class Workbench:
        publications = pub

    app = FastAPI()
    app.include_router(make_diagnostic_input_router(lambda: Workbench()), prefix="/api/v1/research")
    roles = ["viewer"]
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="x", tenant_id="local", username="reader", roles=roles, is_active=True
    )
    before = await counts(pub)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/research/historical-diagnostic-inputs")
        assert response.status_code == 200 and len(response.json()["items"]) == 16
        assert response.json()["verification"] == "references_only_archives_checked_on_registration"
        roles.clear()
        assert (
            await client.get("/api/v1/research/historical-diagnostic-inputs")
        ).status_code == 403
    assert await counts(pub) == before
