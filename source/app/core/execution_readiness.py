"""Bounded read-only runtime guard for the separately migrated execution ledger."""

import asyncio
from contextlib import closing
from functools import lru_cache

from sqlalchemy import bindparam, text

from app.core import execution_schema, sqlite_migrations


@lru_cache(maxsize=1)
def expected_objects():
    definitions = execution_schema.resource()
    tables = tuple(definitions["tables"])
    with closing(sqlite_migrations.reference_database(sqlite_migrations.baseline())) as reference:
        execution_schema.execute_objects(reference, definitions)
        expected = {
            key: value
            for key, value in execution_schema.objects(reference).items()
            if value[1] in tables
        }
    return tables, expected


async def execution_state(session):
    if session.bind.dialect.name != "sqlite":
        return "unsupported_backend"
    tables, expected = await asyncio.to_thread(expected_objects)
    query = text("SELECT name,type,tbl_name,sql FROM sqlite_master WHERE tbl_name IN :tables")
    result = await session.execute(
        query.bindparams(bindparam("tables", expanding=True)), {"tables": tables}
    )
    actual = {
        name: (kind, table, " ".join((sql or "").split()))
        for name, kind, table, sql in result.all()
    }
    if not actual:
        return "uninitialized"
    if actual != expected:
        return "drift"
    rows = (
        await session.execute(
            text("SELECT version,resource_sha256 FROM execution_schema_migrations ORDER BY version")
        )
    ).all()
    return (
        "ready"
        if rows == [(execution_schema.VERSION, execution_schema.RESOURCE_SHA256)]
        else "drift"
    )
