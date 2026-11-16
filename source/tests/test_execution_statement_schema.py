"""Explicit offline migration on empty fixtures, preserving baseline/ledger facts."""

import hashlib
import sqlite3
from contextlib import closing

import pytest
from sqlalchemy.dialects.sqlite import dialect
from sqlalchemy.schema import CreateIndex, CreateTable

from app.core import execution_schema, sqlite_migrations
from app.core import execution_statement_schema as migration
from app.db.models.execution_statement import StatementBase
from scripts.migrate_execution_statements import main


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "statement-migration.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    execution_schema.migrate(path, apply=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("INSERT INTO tenants(tenant_id,name) VALUES('t','Original')")
        connection.execute(
            "INSERT INTO accounts(account_id,tenant_id,venue,base_currency,status) "
            "VALUES('a','t','test','USDT','ACTIVE')"
        )
        connection.commit()
    return path


def original_rows(path):
    with closing(sqlite3.connect(path)) as connection:
        return {
            table: connection.execute(f"SELECT * FROM {table}").fetchall()
            for table in (
                "tenants",
                "accounts",
                sqlite_migrations.JOURNAL,
                execution_schema.JOURNAL,
            )
        }


def test_inspect_is_read_only_apply_is_additive_and_repeat_apply_is_a_noop(database):
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    old = original_rows(database)
    assert migration.migrate(database)["status"] == "migration_required"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    result = migration.migrate(database, apply=True)
    assert result["status"] == "ready" and result["applied"]
    assert migration.migrate(database, apply=True) == dict(status="ready", issues=[], applied=False)
    assert original_rows(database) == old
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute(
            f"SELECT version,resource_sha256 FROM {migration.JOURNAL}"
        ).fetchall() == [(migration.VERSION, migration.RESOURCE_SHA256)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_original_extension_and_baseline_remain_ready_after_statement_migration(database):
    old_resource_hash = execution_schema.RESOURCE_SHA256
    assert migration.migrate(database, apply=True)["applied"]
    assert execution_schema.migrate(database)["status"] == "ready"
    assert execution_schema.RESOURCE_SHA256 == old_resource_hash


@pytest.mark.parametrize("schema", ["none", "baseline_only", "partial_ledger"])
def test_missing_or_drifted_prerequisite_is_not_migrated_implicitly(tmp_path, schema):
    path = tmp_path / "missing-prerequisite.db"
    if schema == "none":
        with sqlite3.connect(path):
            pass
    else:
        sqlite_migrations.migrate(path, initialize=True, apply=True)
        if schema == "partial_ledger":
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("CREATE TABLE execution_fill_facts(wrong TEXT)")
                connection.commit()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    result = migration.migrate(path, apply=True)
    assert result["status"] == "blocked" and result["issues"] == ["execution_ledger_not_ready"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE VIEW execution_statement_documents AS SELECT 1 AS wrong",
        "CREATE TABLE execution_statement_documents(wrong TEXT)",
    ],
)
def test_preexisting_name_collision_blocks_without_adopting_it(database, ddl):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(ddl)
        connection.commit()
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    result = migration.migrate(database, apply=True)
    assert result["status"] == "blocked"
    assert "statement_object_definition_conflict:execution_statement_documents" in result["issues"]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_mid_ddl_failure_rolls_back_every_new_object(database, monkeypatch):
    old = original_rows(database)
    original = execution_schema.execute_objects

    def injected(connection, definitions):
        filename = connection.execute("PRAGMA database_list").fetchone()[2]
        if filename and definitions.get("version") == migration.VERSION:
            connection.execute(next(iter(definitions["tables"].values())))
            raise RuntimeError("injected statement DDL failure")
        original(connection, definitions)

    monkeypatch.setattr(execution_schema, "execute_objects", injected)
    with pytest.raises(RuntimeError, match="statement DDL failure"):
        migration.migrate(database, apply=True)
    with closing(sqlite3.connect(database)) as connection:
        assert not connection.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'execution_statement_%'"
        ).fetchall()
    assert original_rows(database) == old


@pytest.mark.parametrize("change", ["missing_guard", "extra_guard", "journal_version"])
def test_drift_is_not_silently_repaired_or_restamped(database, change):
    migration.migrate(database, apply=True)
    with closing(sqlite3.connect(database)) as connection:
        if change == "missing_guard":
            connection.execute("DROP TRIGGER execution_statement_observations_no_update")
        elif change == "extra_guard":
            connection.execute(
                "CREATE TRIGGER unregistered_statement_trigger BEFORE INSERT "
                "ON execution_statement_observations BEGIN SELECT 1; END"
            )
        else:
            connection.execute("DROP TRIGGER execution_statement_schema_migrations_no_update")
            connection.execute(f"UPDATE {migration.JOURNAL} SET resource_sha256='wrong'")
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    assert migration.migrate(database, apply=True)["status"] == "blocked"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_invalid_resource_is_rejected_before_touching_the_database(database, tmp_path, monkeypatch):
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(migration, "RESOURCE", bad)
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="resource_checksum_mismatch"):
        migration.migrate(database, apply=True)
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_frozen_resource_matches_the_new_orm_and_keeps_prior_resource_untouched():
    definitions = migration.resource()
    for table in StatementBase.metadata.sorted_tables:
        assert (
            str(CreateTable(table).compile(dialect=dialect())) == definitions["tables"][table.name]
        )
        for index in table.indexes:
            assert (
                str(CreateIndex(index).compile(dialect=dialect()))
                == definitions["indexes"][index.name]
            )
    assert len(definitions["triggers"]) == 10


def test_cli_stays_read_only_by_default_and_requires_existing_database(database, tmp_path, capsys):
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    assert main(["--database", str(database)]) == 0
    assert json_result(capsys)["status"] == "migration_required"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert main(["--database", str(database), "--apply"]) == 0
    assert json_result(capsys)["applied"]
    missing = tmp_path / "does-not-exist.db"
    assert main(["--database", str(missing), "--apply"]) == 2
    assert json_result(capsys)["status"] == "blocked" and not missing.exists()


def json_result(capsys):
    import json

    return json.loads(capsys.readouterr().out)
