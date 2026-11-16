"""Checked offline additive SQLite migration; read-only by default.

The frozen application baseline and its one-row journal are never changed. This
extension owns a separate checked journal. No automatic table adoption or drift
repair, and no event/price/fill history rewrite. Application reads only inspect
readiness; applying this extension requires the explicit offline command.
"""

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from importlib.resources import files
from pathlib import Path

from app.core import sqlite_migrations as baseline

VERSION = "execution-journal-20261024-v1"
RESOURCE_SHA256 = "2937ac1c800e2840f3b6fa3ef8486b032c7643938e7a37b3e008ab37cdc81306"
RESOURCE = files("app").joinpath("db/migrations/execution_journal_20261024_v1.json")
JOURNAL = "execution_schema_migrations"


def resource():
    raw = RESOURCE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != RESOURCE_SHA256:
        raise ValueError("ledger_migration_resource_checksum_mismatch")
    result = json.loads(raw)
    if result["version"] != VERSION:
        raise ValueError("ledger_migration_resource_version_mismatch")
    return result


def objects(connection):
    return {
        name: (kind, table, " ".join((sql or "").split()))
        for name, kind, table, sql in connection.execute(
            "SELECT name,type,tbl_name,sql FROM sqlite_master"
        )
    }


def execute_objects(connection, definitions):
    # Do not use executescript: it can commit a transaction before running DDL.
    for group in ("tables", "indexes", "triggers"):
        for sql in definitions[group].values():
            connection.execute(sql)


def inspect(connection, reference, definitions, frozen_resource):
    base_state = baseline.inspect_schema(connection, reference, frozen_resource)
    if base_state["status"] != "ready":
        return dict(
            status="blocked",
            issues=["application_baseline_not_ready"],
            baseline=base_state,
            applied=False,
        )
    expected, actual = objects(reference), objects(connection)
    owned = set().union(*(definitions[group] for group in ("tables", "indexes", "triggers")))
    present = owned & actual.keys()
    if not present:
        return dict(status="migration_required", issues=[], applied=False)
    issues = []
    for name in sorted(owned):
        if name not in actual:
            issues.append("ledger_object_missing:" + name)
        elif actual[name] != expected[name]:
            issues.append("ledger_object_definition_conflict:" + name)
    if JOURNAL not in actual or actual[JOURNAL][0] != "table":
        issues.append("ledger_journal_missing_or_conflicting")
    elif actual[JOURNAL] == expected[JOURNAL]:
        rows = connection.execute(
            f"SELECT version,resource_sha256 FROM {JOURNAL} ORDER BY version"
        ).fetchall()
        if rows != [(VERSION, RESOURCE_SHA256)]:
            issues.append("ledger_journal_version_or_checksum_conflict")
    # Extra indexes/triggers on these tables can alter writes or expose a
    # different identity convention. They require an explicit later migration.
    extension_tables = set(definitions["tables"])
    for name, (_, table, _) in actual.items():
        if table in extension_tables and name not in expected and not name.startswith("sqlite_"):
            issues.append("ledger_unregistered_object:" + name)
    return dict(status="blocked" if issues else "ready", issues=sorted(set(issues)), applied=False)


def migrate(database, *, apply=False):
    definitions = resource()
    path = Path(database).resolve(strict=True)
    frozen_resource = baseline.baseline()
    with closing(baseline.reference_database(frozen_resource)) as reference:
        execute_objects(reference, definitions)
        with closing(
            sqlite3.connect(
                path.as_uri() + ("?mode=rw" if apply else "?mode=ro"), uri=True, timeout=30
            )
        ) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            if not apply:
                connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
            try:
                before = inspect(connection, reference, definitions, frozen_resource)
                if not apply or before["status"] != "migration_required":
                    connection.rollback()
                    return before
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("ledger_migration_existing_foreign_key_violation")
                execute_objects(connection, definitions)
                connection.execute(
                    f"INSERT INTO {JOURNAL} VALUES(?,?,?)",
                    (VERSION, RESOURCE_SHA256, time.time_ns() // 1_000_000),
                )
                after = inspect(connection, reference, definitions, frozen_resource)
                if after["status"] != "ready":
                    raise ValueError(
                        "ledger_migration_postcondition_failed:" + str(after["issues"])
                    )
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("ledger_migration_foreign_key_postcondition_failed")
                connection.commit()
                return {**after, "applied": True}
            except BaseException:
                connection.rollback()
                raise
