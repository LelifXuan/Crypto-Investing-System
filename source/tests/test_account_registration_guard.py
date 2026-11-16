"""Checked SQLite guard migration and append-only registration behavior."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_execution_api import api as api

from app.core import account_registration_schema as guard
from app.core import execution_schema, sqlite_migrations
from app.schemas.execution_api import (
    AccountRegistration,
    AccountRegistrationReceipt,
    ExecutionAccountRead,
)
from app.schemas.execution_import import body_hash, canonical


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "account-guard.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("INSERT INTO tenants(tenant_id,name) VALUES('t','Tenant')")
        connection.execute(
            "INSERT INTO event_store(event_id,event_type,schema_version,source,partition_key,"
            "ts_event,payload) VALUES('unrelated','other.v1',1,'test','p','2026-10-31','{}')"
        )
        connection.commit()
    return path


def _objects(database):
    with closing(sqlite3.connect(database)) as connection:
        return connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE name LIKE 'account_registration_guard%' ORDER BY name"
        ).fetchall()


def _insert_registration(connection, *, corrupted=False):
    request = AccountRegistration(
        request_id=uuid4(), label="Example", venue="venue", reporting_currency="USDT"
    )
    key = body_hash(("t", str(request.request_id)))
    account_id, event_id = "execution-account:" + key, "execution-registration:" + key
    at = datetime(2026, 10, 31, tzinfo=UTC)
    receipt = AccountRegistrationReceipt(
        request_id=request.request_id,
        recorded_by="actor",
        account=ExecutionAccountRead(
            account_id=account_id,
            label="Example",
            venue="venue",
            reporting_currency="USDT",
            status="ACTIVE",
            registered_at=at,
        ),
    )
    payload = {
        "request_hash": "wrong" if corrupted else body_hash(request),
        "request": canonical(request),
        "receipt": receipt.model_dump(mode="json"),
    }
    connection.execute(
        "INSERT INTO accounts(account_id,tenant_id,venue,base_currency,status,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (account_id, "t", "venue", "USDT", "ACTIVE", at.isoformat()),
    )
    connection.execute(
        "INSERT INTO event_store(event_id,event_type,schema_version,source,partition_key,"
        "idempotency_key,ts_event,ts_ingest,payload) VALUES(?,?,?,?,?,?,?,?,?)",
        (
            event_id,
            "execution.account.registered.v1",
            1,
            "execution-accounts:" + body_hash("t"),
            account_id,
            event_id,
            at.isoformat(),
            at.isoformat(),
            json.dumps(payload),
        ),
    )
    return event_id


def test_read_only_plan_and_additive_idempotent_migration(database):
    with closing(sqlite3.connect(database)) as connection:
        event_id = _insert_registration(connection)
        connection.commit()
        before = connection.execute("SELECT * FROM event_store ORDER BY event_id").fetchall()
    original_hash = hashlib.sha256(database.read_bytes()).hexdigest()
    assert guard.migrate(database) == {
        "status": "migration_required",
        "issues": [],
        "applied": False,
    }
    assert hashlib.sha256(database.read_bytes()).hexdigest() == original_hash
    assert guard.migrate(database, apply=True) == {"status": "ready", "issues": [], "applied": True}
    assert guard.migrate(database, apply=True) == {
        "status": "ready",
        "issues": [],
        "applied": False,
    }
    with closing(sqlite3.connect(database)) as connection:
        assert (
            connection.execute("SELECT * FROM event_store ORDER BY event_id").fetchall() == before
        )
        for statement in (
            "UPDATE event_store SET payload='{}' WHERE event_id=?",
            "DELETE FROM event_store WHERE event_id=?",
            "UPDATE event_store SET event_type='other.v1' WHERE event_id=?",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="account_registration_append_only"):
                connection.execute(statement, (event_id,))
        with pytest.raises(sqlite3.IntegrityError, match="account_registration_append_only"):
            connection.execute(
                "INSERT OR REPLACE INTO event_store(event_id,event_type,schema_version,source,"
                "partition_key,ts_event,payload) VALUES(?, 'other.v1', 1, 'test', 'p', "
                "'2026-10-31', '{}')",
                (event_id,),
            )
        connection.execute("UPDATE event_store SET payload='{}' WHERE event_id='unrelated'")
        with pytest.raises(
            sqlite3.IntegrityError, match="account_registration_guard_journal_append_only"
        ):
            connection.execute(f"DELETE FROM {guard.JOURNAL}")
        with pytest.raises(
            sqlite3.IntegrityError, match="account_registration_guard_journal_append_only"
        ):
            connection.execute(
                f"INSERT OR REPLACE INTO {guard.JOURNAL}(version,resource_sha256,applied_at_ms) "
                "VALUES(?, 'different', 0)",
                (guard.VERSION,),
            )
        connection.rollback()


def test_corrupt_existing_registration_prevents_guard_installation(database):
    with closing(sqlite3.connect(database)) as connection:
        _insert_registration(connection, corrupted=True)
        connection.commit()
    with pytest.raises(ValueError, match="account_guard_existing_registration_invalid"):
        guard.migrate(database, apply=True)
    assert _objects(database) == []


def test_missing_existing_registration_prevents_guard_installation(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "INSERT INTO accounts(account_id,tenant_id,venue,base_currency,status) "
            "VALUES('execution-account:orphan','t','venue','USDT','ACTIVE')"
        )
        connection.commit()
    with pytest.raises(ValueError, match="account_guard_existing_registration_invalid"):
        guard.migrate(database, apply=True)
    assert _objects(database) == []


def test_partial_or_conflicting_guard_is_not_adopted(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE account_registration_guard_migrations(wrong TEXT)")
        connection.commit()
    result = guard.migrate(database, apply=True)
    assert result["status"] == "blocked"
    assert "account_guard_object_conflict:account_registration_guard_migrations" in result["issues"]


def test_altered_guard_definition_is_not_silently_repaired(database):
    assert guard.migrate(database, apply=True)["status"] == "ready"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("DROP TRIGGER account_registration_guard_no_update")
        connection.execute(
            "CREATE TRIGGER account_registration_guard_no_update BEFORE UPDATE ON event_store "
            "BEGIN SELECT 1; END"
        )
        connection.commit()
    result = guard.migrate(database, apply=True)
    assert result["status"] == "blocked"
    assert "account_guard_object_conflict:account_registration_guard_no_update" in result["issues"]


def test_offline_cli_is_read_only_unless_apply_is_explicit(database):
    script = (
        Path(__file__).resolve().parents[1] / "scripts" / "migrate_account_registration_guard.py"
    )
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    read = subprocess.run(
        [sys.executable, str(script), "--database", str(database)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(read.stdout)["status"] == "migration_required"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    applied = subprocess.run(
        [sys.executable, str(script), "--database", str(database), "--apply"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(applied.stdout)["status"] == "ready"


def test_failure_during_install_rolls_back_all_ddl(database, monkeypatch):
    def fail_after_table(connection, definitions):
        connection.execute(next(iter(definitions["tables"].values())))
        raise RuntimeError("injected install failure")

    monkeypatch.setattr(execution_schema, "execute_objects", fail_after_table)
    with pytest.raises(RuntimeError, match="injected install failure"):
        guard.migrate(database, apply=True)
    assert _objects(database) == []


@pytest.mark.asyncio
async def test_registration_fails_closed_if_guard_is_missing(api):
    client, _, manager, _, _ = api
    async with manager.writer_session() as session:
        await session.execute(text("DROP TRIGGER account_registration_guard_no_update"))
    response = await client.post(
        "/api/v1/execution/accounts",
        json={
            "request_id": str(uuid4()),
            "label": "Example",
            "venue": "venue",
            "reporting_currency": "USDT",
        },
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "ledger_account_guard_unavailable"
