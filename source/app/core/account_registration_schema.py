"""Checked, offline SQLite guard for retained account-registration facts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core import execution_schema, sqlite_migrations

VERSION = "account-registration-guard-20261031-v1"
RESOURCE_SHA256 = "450140f8a1f7d7055f25fbadeb072b8ae9e94fc69055eb06c09cb1cab05970f4"
RESOURCE = files("app").joinpath("db/migrations/account_registration_guard_20261031_v1.json")
JOURNAL = "account_registration_guard_migrations"


def resource():
    raw = RESOURCE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != RESOURCE_SHA256:
        raise ValueError("account_guard_resource_checksum_mismatch")
    definitions = json.loads(raw)
    if definitions.get("version") != VERSION:
        raise ValueError("account_guard_resource_version_mismatch")
    return definitions


def _normalized(sql):
    return " ".join((sql or "").strip().rstrip(";").split())


def _objects_match(actual, definitions):
    expected = {
        name: ("table" if group == "tables" else "trigger", _normalized(sql))
        for group in ("tables", "triggers")
        for name, sql in definitions[group].items()
    }
    issues = []
    for name, (kind, sql) in expected.items():
        item = actual.get(name)
        if item is None:
            issues.append("account_guard_object_missing:" + name)
        elif item[0] != kind or _normalized(item[2]) != sql:
            issues.append("account_guard_object_conflict:" + name)
    return issues


def _validate_old_registrations(connection):
    # Do not install immutable guards over inconsistent existing records.
    from app.schemas.execution_import import body_hash
    from app.services.execution_accounts import _verified_registration

    orphan = connection.execute(
        "SELECT account_id FROM accounts WHERE account_id LIKE 'execution-account:%' "
        "AND NOT EXISTS (SELECT 1 FROM event_store WHERE partition_key=accounts.account_id "
        "AND event_type='execution.account.registered.v1') LIMIT 1"
    ).fetchone()
    if orphan:
        raise ValueError("account_guard_existing_registration_invalid")
    columns = (
        "event_id,event_type,schema_version,source,partition_key,idempotency_key,"
        "ts_event,ts_ingest,payload"
    )
    rows = connection.execute(
        f"SELECT {columns} FROM event_store "
        "WHERE event_type=? OR event_id LIKE 'execution-registration:%'",
        ("execution.account.registered.v1",),
    )
    for item in rows:
        try:
            event = SimpleNamespace(
                event_id=item[0],
                event_type=item[1],
                schema_version=item[2],
                source=item[3],
                partition_key=item[4],
                idempotency_key=item[5],
                ts_event=datetime.fromisoformat(item[6]),
                ts_ingest=datetime.fromisoformat(item[7]),
                payload=json.loads(item[8]),
            )
            account = connection.execute(
                "SELECT account_id,tenant_id,venue,base_currency,created_at FROM accounts "
                "WHERE account_id=?",
                (event.partition_key,),
            ).fetchone()
            if account is None:
                raise ValueError("account_missing")
            row = SimpleNamespace(
                account_id=account[0],
                tenant_id=account[1],
                venue=account[2],
                base_currency=account[3],
                created_at=datetime.fromisoformat(account[4]),
            )
            _verified_registration(
                event,
                row,
                tenant_id=row.tenant_id,
                source="execution-accounts:" + body_hash(row.tenant_id),
            )
        except (TypeError, ValueError, KeyError, AttributeError, json.JSONDecodeError) as error:
            raise ValueError("account_guard_existing_registration_invalid") from error


def inspect(connection, reference, definitions, frozen):
    baseline = sqlite_migrations.inspect_schema(connection, reference, frozen)
    if baseline["status"] != "ready":
        return {"status": "blocked", "issues": ["application_baseline_not_ready"], "applied": False}
    actual = execution_schema.objects(connection)
    owned = set(definitions["tables"]) | set(definitions["triggers"])
    if not owned.intersection(actual):
        return {"status": "migration_required", "issues": [], "applied": False}
    issues = _objects_match(actual, definitions)
    if not issues:
        rows = connection.execute(f"SELECT version,resource_sha256 FROM {JOURNAL}").fetchall()
        if rows != [(VERSION, RESOURCE_SHA256)]:
            issues.append("account_guard_journal_conflict")
    for name, (_, table, _) in actual.items():
        if table == JOURNAL and name not in owned and not name.startswith("sqlite_"):
            issues.append("account_guard_unregistered_journal_object:" + name)
    return {
        "status": "blocked" if issues else "ready",
        "issues": sorted(set(issues)),
        "applied": False,
    }


def migrate(database, *, apply=False):
    definitions = resource()
    path = Path(database).resolve(strict=True)
    frozen = sqlite_migrations.baseline()
    with closing(sqlite_migrations.reference_database(frozen)) as reference:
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
                before = inspect(connection, reference, definitions, frozen)
                if not apply or before["status"] != "migration_required":
                    connection.rollback()
                    return before
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("account_guard_existing_foreign_key_violation")
                _validate_old_registrations(connection)
                execution_schema.execute_objects(connection, definitions)
                connection.execute(
                    f"INSERT INTO {JOURNAL} VALUES(?,?,?)",
                    (VERSION, RESOURCE_SHA256, time.time_ns() // 1_000_000),
                )
                after = inspect(connection, reference, definitions, frozen)
                if after["status"] != "ready":
                    raise ValueError("account_guard_postcondition_failed:" + str(after["issues"]))
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("account_guard_postcondition_foreign_key_violation")
                connection.commit()
                return {**after, "applied": True}
            except BaseException:
                connection.rollback()
                raise


async def require_guard(session):
    """Fail closed if a caller tries to register without the checked guard."""
    if session.get_bind().dialect.name != "sqlite":
        raise ValueError("ledger_account_guard_unavailable")
    try:
        definitions = resource()
        rows = await session.execute(text("SELECT name,type,tbl_name,sql FROM sqlite_master"))
        actual = {name: (kind, table, sql) for name, kind, table, sql in rows}
        if _objects_match(actual, definitions):
            raise ValueError("account_guard_drift")
        journal = (
            await session.execute(text(f"SELECT version,resource_sha256 FROM {JOURNAL}"))
        ).all()
        if journal != [(VERSION, RESOURCE_SHA256)]:
            raise ValueError("account_guard_journal_conflict")
    except (ValueError, OSError, SQLAlchemyError) as error:
        raise ValueError("ledger_account_guard_unavailable") from error
