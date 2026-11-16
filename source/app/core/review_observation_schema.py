"""Additive, offline migration for versioned post-hoc strategy observations."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateTable

from app.db.models.market import StrategySignalReviewObservation

TABLE = StrategySignalReviewObservation.__tablename__
VERSION = "strategy-review-observation-schema-v1"


def _signature(connection: sqlite3.Connection) -> tuple | None:
    table = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)
    ).fetchone()
    if not table:
        return None
    ddl = " ".join(str(table[0]).strip().rstrip(";").split())
    columns = tuple(tuple(row[1:]) for row in connection.execute(f'PRAGMA table_xinfo("{TABLE}")'))
    unique = []
    for index in connection.execute(f'PRAGMA index_list("{TABLE}")'):
        if not index[2]:
            continue
        # SQLite, not user input, supplies index names; double-quote them.
        name = str(index[1]).replace('"', '""')
        names = tuple(
            (str(row[2]) if row[2] is not None else "<expression>", row[3], row[4])
            for row in connection.execute(f'PRAGMA index_xinfo("{name}")')
            if row[5]
        )
        unique.append((str(index[3]), bool(index[4]), names))
    return ddl, columns, tuple(sorted(unique))


def _definition() -> tuple[str, tuple]:
    ddl = str(
        CreateTable(StrategySignalReviewObservation.__table__).compile(dialect=sqlite.dialect())
    )
    with closing(sqlite3.connect(":memory:")) as reference:
        reference.execute(ddl)
        signature = _signature(reference)
    if signature is None:
        raise ValueError("review_observation_reference_missing")
    return ddl, signature


def migrate(database: Path, *, apply: bool = False) -> dict:
    """Inspect by default; only --apply creates the new table, transactionally."""
    path = Path(database).resolve(strict=True)
    if not path.is_file():
        raise ValueError("review_observation_database_not_file")
    ddl, expected = _definition()
    with closing(
        sqlite3.connect(path.as_uri() + ("?mode=rw" if apply else "?mode=ro"), uri=True, timeout=30)
    ) as connection:
        if not apply:
            connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        try:
            required = {
                "strategy_signal": {
                    "signal_key",
                    "signal_type",
                    "instrument_id",
                    "timeframe",
                    "signal_ts",
                    "direction",
                    "signal_state",
                },
                "strategy_signal_outcome": {
                    "signal_key",
                    "signal_type",
                    "instrument_id",
                    "timeframe",
                    "signal_ts",
                    "payload_json",
                },
            }
            for table, columns in required.items():
                actual_columns = {
                    row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')
                }
                if not columns <= actual_columns:
                    connection.rollback()
                    return {
                        "status": "blocked",
                        "version": VERSION,
                        "reason": "application_schema_missing",
                    }
            actual = _signature(connection)
            if actual is not None and actual != expected:
                connection.rollback()
                return {"status": "blocked", "version": VERSION, "reason": "schema_conflict"}
            if actual is not None:
                connection.rollback()
                return {"status": "ready", "version": VERSION, "applied": False}
            if not apply:
                connection.rollback()
                return {"status": "migration_required", "version": VERSION, "applied": False}
            connection.execute(ddl)
            if _signature(connection) != expected:
                raise ValueError("review_observation_postcondition_failed")
            connection.commit()
            return {"status": "ready", "version": VERSION, "applied": True}
        except BaseException:
            connection.rollback()
            raise
