"""Read-only bounded schema checks for report_input service entry points."""

import asyncio
import logging
import sqlite3
from contextlib import closing
from functools import lru_cache

from sqlalchemy import bindparam, text

from app.core import execution_report_schema as report_input_schema
from app.core import execution_schema, sqlite_migrations
from app.core.execution_basis_readiness import basis_state
from app.core.execution_cash_readiness import cash_state

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def expected_objects():
    definitions = report_input_schema.resource()
    tables = tuple(definitions["tables"])
    with closing(
        report_input_schema.reference_database(definitions, sqlite_migrations.baseline())
    ) as reference:
        expected = {
            name: value
            for name, value in execution_schema.objects(reference).items()
            if value[1] in tables
        }
    return tables, expected


async def report_input_state(session):
    try:
        for name, check in (("basis", basis_state), ("cash", cash_state)):
            prerequisite = await check(session)
            if prerequisite != "ready":
                return name + "_" + prerequisite
        tables, expected = await asyncio.to_thread(expected_objects)
    except (ValueError, OSError, sqlite3.Error) as error:
        logger.warning("report_input schema resource unavailable: %s", type(error).__name__)
        return "resource_unavailable"
    query = text(
        "SELECT name,type,tbl_name,sql FROM sqlite_master "
        "WHERE tbl_name IN :tables OR substr(name,1,23)='execution_report_input_'"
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
                "FROM execution_report_input_schema_migrations ORDER BY version"
            )
        )
    ).all()
    return (
        "ready"
        if versions == [(report_input_schema.VERSION, report_input_schema.RESOURCE_SHA256)]
        else "drift"
    )


async def require_report_input_storage(session):
    state = await report_input_state(session)
    if state != "ready":
        raise ValueError("report_input_schema_" + state)
