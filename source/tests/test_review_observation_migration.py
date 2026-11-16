"""The additive review migration must preserve existing facts and reject drift."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app.core import review_observation_schema as schema
from app.core.review_observation_schema import TABLE, migrate


def legacy_database(path):
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE strategy_signal (
                signal_key TEXT, signal_type TEXT, instrument_id TEXT, timeframe TEXT,
                signal_ts TEXT, direction TEXT, signal_state TEXT
            );
            CREATE TABLE strategy_signal_outcome (
                signal_key TEXT, signal_type TEXT, instrument_id TEXT, timeframe TEXT,
                signal_ts TEXT, payload_json TEXT, outcome_status TEXT
            );
            INSERT INTO strategy_signal VALUES ('s', 'market_strategy_signal', 'btc', '1h',
                '2024-01-01T00:00:00Z', 'long', 'LONG_TRIGGERED');
            INSERT INTO strategy_signal_outcome VALUES ('s', 'market_strategy_signal', 'btc', '1h',
                '2024-01-01T00:00:00Z', '{}', 'tp1_hit');
            """
        )


def old_rows(path):
    with sqlite3.connect(path) as connection:
        return (
            connection.execute("SELECT * FROM strategy_signal").fetchall(),
            connection.execute("SELECT * FROM strategy_signal_outcome").fetchall(),
        )


def test_dry_run_is_read_only_and_apply_preserves_existing_rows(tmp_path):
    path = tmp_path / "legacy.db"
    legacy_database(path)
    old = old_rows(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert migrate(path)["status"] == "migration_required"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    result = migrate(path, apply=True)
    assert result["status"] == "ready" and result["applied"] is True
    assert old_rows(path) == old
    assert migrate(path, apply=True) == {
        "status": "ready",
        "version": result["version"],
        "applied": False,
    }
    with sqlite3.connect(path) as connection:
        assert connection.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0] == 0
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_conflicting_table_blocks_without_modifying_any_rows(tmp_path):
    path = tmp_path / "conflict.db"
    legacy_database(path)
    with sqlite3.connect(path) as connection:
        connection.execute(f'CREATE TABLE "{TABLE}" (id INTEGER PRIMARY KEY, note TEXT)')
        connection.execute(f'INSERT INTO "{TABLE}" VALUES (1, "sentinel")')
    old = old_rows(path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    assert migrate(path, apply=True)["reason"] == "schema_conflict"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert old_rows(path) == old
    with sqlite3.connect(path) as connection:
        assert connection.execute(f'SELECT * FROM "{TABLE}"').fetchall() == [(1, "sentinel")]


def test_extra_unique_constraint_is_reported_as_drift(tmp_path):
    path = tmp_path / "unique-drift.db"
    legacy_database(path)
    migrate(path, apply=True)
    with sqlite3.connect(path) as connection:
        connection.execute(
            f'CREATE UNIQUE INDEX review_bad_constraint ON "{TABLE}" (observation_version)'
        )
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    assert migrate(path, apply=True)["reason"] == "schema_conflict"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_unrelated_sqlite_database_is_never_modified(tmp_path):
    path = tmp_path / "other.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")
        connection.execute("INSERT INTO unrelated VALUES ('sentinel')")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    assert migrate(path, apply=True)["reason"] == "application_schema_missing"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_failed_postcondition_rolls_back_new_table(tmp_path, monkeypatch):
    path = tmp_path / "rollback.db"
    legacy_database(path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    ddl, expected = schema._definition()
    signature = schema._signature
    monkeypatch.setattr(schema, "_definition", lambda: (ddl, expected))

    def broken_after_create(connection):
        current = signature(connection)
        return ("invalid",) if current is not None else None

    monkeypatch.setattr(schema, "_signature", broken_after_create)
    with pytest.raises(ValueError, match="postcondition_failed"):
        migrate(path, apply=True)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    with sqlite3.connect(path) as connection:
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)
            ).fetchone()
            is None
        )


def test_migration_cli_is_read_only_by_default(tmp_path):
    path = tmp_path / "cli.db"
    legacy_database(path)
    script = Path(__file__).resolve().parents[1] / "scripts" / "migrate_review_observation.py"
    result = subprocess.run(
        [sys.executable, str(script), "--database", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["status"] == "migration_required"
