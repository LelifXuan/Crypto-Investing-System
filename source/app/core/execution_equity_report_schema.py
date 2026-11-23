"""Explicit additive equity_report migration; the prior ledger stays unchanged."""

import json
import sqlite3
import time
from contextlib import closing
from importlib.resources import files
from pathlib import Path

from app.core import execution_basis_schema as basis_schema
from app.core import execution_cash_schema as cash_schema
from app.core import execution_report_schema as report_schema
from app.core import execution_schema, sqlite_migrations
from app.core.migration_hash import matches

VERSION = "execution-equity-reports-20261026-v1"
RESOURCE_SHA256 = "1108d9f01f54e3707411c16de18091ea42ace7aa1763f404a7be2fc5c51def49"
RESOURCE = files("app").joinpath("db/migrations/execution_equity_reports_20261026_v1.json")
JOURNAL = "execution_equity_report_schema_migrations"


def resource():
    raw = RESOURCE.read_bytes()
    # 换行口径规范化后比对：同批资源分别按 CRLF / LF 签名，而检出一律是 LF。
    # 只统一换行，内容改动仍会被拒绝（见 app/core/migration_resource_checksum.py）。
    if not matches(raw, RESOURCE_SHA256):
        raise ValueError("equity_report_migration_resource_checksum_mismatch")
    result = json.loads(raw)
    if not isinstance(result, dict) or any(
        not isinstance(result.get(group), dict) for group in ("tables", "indexes", "triggers")
    ):
        raise ValueError("equity_report_migration_resource_invalid")
    if result.get("version") != VERSION:
        raise ValueError("equity_report_migration_resource_version_mismatch")
    return result


def inspect(connection, reference, definitions, frozen_baseline):
    for parent in (report_schema,):
        prerequisite = parent.inspect(connection, reference, parent.resource(), frozen_baseline)
        if prerequisite["status"] != "ready":
            return dict(
                status="blocked", issues=["equity_report_prerequisite_not_ready"], applied=False
            )
    expected = execution_schema.objects(reference)
    actual = execution_schema.objects(connection)
    owned = set().union(*(definitions[group] for group in ("tables", "indexes", "triggers")))
    unexpected = [
        name
        for name in actual
        if name.startswith("execution_equity_report_") and name not in expected
    ]
    if not owned & actual.keys() and not unexpected:
        return dict(status="migration_required", issues=[], applied=False)
    issues = ["equity_report_unregistered_object:" + name for name in unexpected]
    for name in sorted(owned):
        if name not in actual:
            issues.append("equity_report_object_missing:" + name)
        elif actual[name] != expected[name]:
            issues.append("equity_report_object_definition_conflict:" + name)
    if JOURNAL in actual and actual[JOURNAL] == expected[JOURNAL]:
        rows = connection.execute(
            f"SELECT version,resource_sha256 FROM {JOURNAL} ORDER BY version"
        ).fetchall()
        if rows != [(VERSION, RESOURCE_SHA256)]:
            issues.append("equity_report_journal_version_or_checksum_conflict")
    for name, (_, table, _) in actual.items():
        if (
            table in definitions["tables"]
            and name not in expected
            and not name.startswith("sqlite_")
        ):
            issues.append("equity_report_unregistered_object:" + name)
    return dict(status="blocked" if issues else "ready", issues=sorted(set(issues)), applied=False)


def reference_database(definitions, frozen_baseline):
    connection = sqlite_migrations.reference_database(frozen_baseline)
    try:
        execution_schema.execute_objects(connection, execution_schema.resource())
        execution_schema.execute_objects(connection, basis_schema.resource())
        execution_schema.execute_objects(connection, cash_schema.resource())
        execution_schema.execute_objects(connection, report_schema.resource())
        execution_schema.execute_objects(connection, definitions)
        return connection
    except BaseException:
        connection.close()
        raise


def migrate(database, *, apply=False):
    definitions = resource()
    path = Path(database).resolve(strict=True)
    frozen_baseline = sqlite_migrations.baseline()
    with closing(reference_database(definitions, frozen_baseline)) as reference:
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
                before = inspect(connection, reference, definitions, frozen_baseline)
                if not apply or before["status"] != "migration_required":
                    connection.rollback()
                    return before
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("equity_report_migration_existing_foreign_key_violation")
                execution_schema.execute_objects(connection, definitions)
                connection.execute(
                    f"INSERT INTO {JOURNAL} VALUES(?,?,?)",
                    (VERSION, RESOURCE_SHA256, time.time_ns() // 1_000_000),
                )
                after = inspect(connection, reference, definitions, frozen_baseline)
                if after["status"] != "ready":
                    raise ValueError(
                        "equity_report_migration_postcondition_failed:" + str(after["issues"])
                    )
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("equity_report_migration_foreign_key_postcondition_failed")
                connection.commit()
                return {**after, "applied": True}
            except BaseException:
                connection.rollback()
                raise
