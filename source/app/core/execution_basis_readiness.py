"""Read-only bounded schema checks for basis service entry points."""

import asyncio
import logging
import sqlite3
from contextlib import closing
from functools import lru_cache

from sqlalchemy import bindparam, text

from app.core import execution_basis_schema as basis_schema
from app.core import execution_schema, sqlite_migrations
from app.core.execution_readiness import execution_state

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def expected_objects():
    definitions = basis_schema.resource()
    tables = tuple(definitions["tables"])
    with closing(
        basis_schema.reference_database(definitions, sqlite_migrations.baseline())
    ) as reference:
        expected = {
            name: value
            for name, value in execution_schema.objects(reference).items()
            if value[1] in tables
        }
    return tables, expected


async def basis_state(session):
    prerequisite = await execution_state(session)
    if prerequisite != "ready":
        return "ledger_" + prerequisite
    try:
        tables, expected = await asyncio.to_thread(expected_objects)
    except (ValueError, OSError, sqlite3.Error) as error:
        logger.warning("basis schema resource unavailable: %s", type(error).__name__)
        return "resource_unavailable"
    query = text(
        "SELECT name,type,tbl_name,sql FROM sqlite_master "
        "WHERE tbl_name IN :tables OR substr(name,1,16)='execution_basis_'"
    )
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
                "FROM execution_basis_schema_migrations ORDER BY version"
            )
        )
    ).all()
    return (
        "ready" if versions == [(basis_schema.VERSION, basis_schema.RESOURCE_SHA256)] else "drift"
    )


async def require_basis_storage(session):
    state = await basis_state(session)
    if state != "ready":
        raise ValueError("basis_schema_" + state)
