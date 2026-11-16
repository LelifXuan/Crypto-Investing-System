"""Versioned index compatibility upgrade, independent of legacy Alembic stamps.

Startup calls this before any workers. No fact, snapshot or archive is rewritten.
The PostgreSQL migration is intentionally not claimed here: that deployment
requires its own checked migration baseline and concurrent-index procedure.
"""

import logging

from sqlalchemy import text
from sqlalchemy.schema import CreateIndex

from app.db.models.eventing import RESEARCH_QUERY_INDEXES

RESEARCH_INDEX_VERSION = "research-query-indexes-v1"
logger = logging.getLogger("uvicorn.error")


def normalize_research_ddl(sql):
    # JSON keys and partial-index string values are case-sensitive. Comparing
    # case-folded DDL would bless a different index (e.g. ASSET instead of asset).
    return " ".join(sql.strip().rstrip(";").split())


def ensure_research_indexes(connection):
    if connection.dialect.name != "sqlite":
        return
    tables = connection.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='event_store'"
    ).fetchone()
    if tables is None:
        return
    existing = dict(
        connection.execute(
            text(
                "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='event_store'"
            )
        ).all()
    )

    created = []
    # Check all known names before mutation. A conflicting definition must not
    # silently masquerade as an installed version or trigger automatic DROP.
    statements = {
        index.name: str(CreateIndex(index).compile(connection)) for index in RESEARCH_QUERY_INDEXES
    }
    for name, sql in statements.items():
        if name in existing and normalize_research_ddl(
            existing[name] or ""
        ) != normalize_research_ddl(sql):
            raise ValueError(f"research_index_definition_conflict:{name}")
    # SQLite's legacy driver mode does not BEGIN for DDL. Make index creation
    # transactional even on an old schema with no preceding DML operation.
    missing = set(statements) - existing.keys()
    if missing:
        logger.info("%s installing=%s", RESEARCH_INDEX_VERSION, ",".join(sorted(missing)))
    if missing and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    for name, sql in statements.items():
        if name not in existing:
            connection.exec_driver_sql(sql)
            created.append(name)
    logger.info("%s ready; created=%s", RESEARCH_INDEX_VERSION, ",".join(created) or "none")
