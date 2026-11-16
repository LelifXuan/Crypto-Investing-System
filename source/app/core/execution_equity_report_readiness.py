"""Read-only bounded schema checks for equity_report service entry points."""

import asyncio
import logging
import sqlite3
from contextlib import closing
from functools import lru_cache

from sqlalchemy import bindparam, text

from app.core import execution_equity_report_schema as equity_report_schema
from app.core import execution_schema, sqlite_migrations
from app.core.execution_report_readiness import report_input_state

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def expected_objects():
    definitions = equity_report_schema.resource()
    tables = tuple(definitions["tables"])
    with closing(
        equity_report_schema.reference_database(definitions, sqlite_migrations.baseline())
    ) as reference:
        expected = {
            name: value
            for name, value in execution_schema.objects(reference).items()
            if value[1] in tables
        }
    return tables, expected


async def equity_report_state(session):
    try:
        for name, check in (("report_input", report_input_state),):
            prerequisite = await check(session)
            if prerequisite != "ready":
                return name + "_" + prerequisite
        tables, expected = await asyncio.to_thread(expected_objects)
    except (ValueError, OSError, sqlite3.Error) as error:
        logger.warning("equity_report schema resource unavailable: %s", type(error).__name__)
        return "resource_unavailable"
    query = text(
        "SELECT name,type,tbl_name,sql FROM sqlite_master "
        "WHERE tbl_name IN :tables OR substr(name,1,24)='execution_equity_report_'"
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
                "FROM execution_equity_report_schema_migrations ORDER BY version"
            )
        )
    ).all()
    return (
        "ready"
        if versions == [(equity_report_schema.VERSION, equity_report_schema.RESOURCE_SHA256)]
        else "drift"
    )


async def require_equity_report_storage(session):
    state = await equity_report_state(session)
    if state != "ready":
        raise ValueError("equity_report_schema_" + state)
