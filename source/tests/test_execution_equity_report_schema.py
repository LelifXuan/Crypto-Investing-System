"""Additive explicit migration; only empty, owned databases are used."""

import hashlib
import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import create_engine

from app.core import (
    execution_basis_schema,
    execution_cash_schema,
    execution_report_schema,
    execution_schema,
    sqlite_migrations,
)
from app.core import execution_equity_report_schema as schema
from app.db.models.execution_equity_reports import EquityReportBase


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "equity-reports.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    execution_schema.migrate(path, apply=True)
    execution_basis_schema.migrate(path, apply=True)
    execution_cash_schema.migrate(path, apply=True)
    execution_report_schema.migrate(path, apply=True)
    return path


def test_read_only_inspection_additive_apply_and_idempotency(database):
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    assert schema.migrate(database)["status"] == "migration_required"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert schema.migrate(database, apply=True) == dict(status="ready", issues=[], applied=True)
    assert schema.migrate(database, apply=True) == dict(status="ready", issues=[], applied=False)
    assert execution_basis_schema.migrate(database)["status"] == "ready"
    assert execution_cash_schema.migrate(database)["status"] == "ready"


@pytest.mark.parametrize(
    "drift", ["missing_trigger", "foreign_trigger", "unknown_table", "version"]
)
def test_schema_drift_is_blocked_without_repair(database, drift):
    schema.migrate(database, apply=True)
    with closing(sqlite3.connect(database)) as connection:
        if drift == "missing_trigger":
            connection.execute("DROP TRIGGER execution_equity_report_facts_no_update")
        elif drift == "foreign_trigger":
            connection.execute(
                "CREATE TRIGGER intruder AFTER INSERT ON execution_equity_report_facts "
                "BEGIN SELECT 1; END"
            )
        elif drift == "unknown_table":
            connection.execute("CREATE TABLE execution_equity_report_unknown (id TEXT)")
        else:
            connection.execute("DROP TRIGGER execution_equity_report_schema_migrations_no_update")
            connection.execute(
                "UPDATE execution_equity_report_schema_migrations SET resource_sha256='wrong'"
            )
        connection.commit()
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    assert schema.migrate(database, apply=True)["status"] == "blocked"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_model_and_frozen_ddl_match_exactly(database):
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as connection:
            EquityReportBase.metadata.create_all(connection)
            actual = execution_schema.objects(connection.connection.driver_connection)
        definitions = schema.resource()
        assert len(definitions["tables"]) == 4 and len(definitions["triggers"]) == 8
        with closing(
            schema.reference_database(definitions, sqlite_migrations.baseline())
        ) as reference:
            expected = execution_schema.objects(reference)
        for name, value in actual.items():
            if value[1] in EquityReportBase.metadata.tables:
                assert value == expected[name]
    finally:
        engine.dispose()


def test_missing_prerequisite_and_missing_path_do_not_create_storage(tmp_path):
    path = tmp_path / "empty.db"
    sqlite3.connect(path).close()
    assert schema.migrate(path, apply=True)["status"] == "blocked"
    with pytest.raises(FileNotFoundError):
        schema.migrate(tmp_path / "missing.db", apply=True)
    assert not (tmp_path / "missing.db").exists()


def test_injected_partial_ddl_rolls_back(database, monkeypatch):
    original = execution_schema.execute_objects
    reference = schema.reference_database(schema.resource(), sqlite_migrations.baseline())
    monkeypatch.setattr(schema, "reference_database", lambda *_: reference)

    def failure(connection, definitions):
        if definitions.get("version") == schema.VERSION:
            connection.execute(next(iter(definitions["tables"].values())))
            raise RuntimeError("injected target DDL failure")
        return original(connection, definitions)

    monkeypatch.setattr(execution_schema, "execute_objects", failure)
    with pytest.raises(RuntimeError, match="injected"):
        schema.migrate(database, apply=True)
    with closing(sqlite3.connect(database)) as connection:
        assert not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name LIKE 'execution_equity_report_%'"
        ).fetchall()
