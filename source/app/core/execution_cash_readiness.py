"""Read-only bounded schema checks for cash service entry points."""

import asyncio
from contextlib import closing
from functools import lru_cache

from sqlalchemy import bindparam, text

from app.core import execution_cash_schema, execution_schema, sqlite_migrations
from app.core.execution_readiness import execution_state


@lru_cache(maxsize=1)
def expected_objects():
    definitions = execution_cash_schema.resource()
    tables = tuple(definitions["tables"])
    with closing(
        execution_cash_schema.reference_database(definitions, sqlite_migrations.baseline())
    ) as reference:
        expected = {
            name: value
            for name, value in execution_schema.objects(reference).items()
            if value[1] in tables
        }
    return tables, expected


async def cash_state(session):
    prerequisite = await execution_state(session)
    if prerequisite != "ready":
        return "ledger_" + prerequisite
    tables, expected = await asyncio.to_thread(expected_objects)
    query = text("SELECT name,type,tbl_name,sql FROM sqlite_master WHERE tbl_name IN :tables")
    rows = await session.execute(
        query.bindparams(bindparam("tables", expanding=True)), {"tables": tables}
    )
    actual = {
        name: (kind, table, " ".join((sql or "").split())) for name, kind, table, sql in rows.all()
    }
    if not actual:
        return "uninitialized"
    if actual != expected:
        return "drift"
    versions = (
        await session.execute(
            text(
                "SELECT version,resource_sha256 "
                "FROM execution_cash_schema_migrations ORDER BY version"
            )
        )
    ).all()
    return (
        "ready"
        if versions == [(execution_cash_schema.VERSION, execution_cash_schema.RESOURCE_SHA256)]
        else "drift"
    )


async def require_cash_storage(session):
    state = await cash_state(session)
    if state != "ready":
        raise ValueError("cash_schema_" + state)
