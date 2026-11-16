"""Candidate migration checks use only minimal owned baselines."""

import hashlib
import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import create_engine

from app.core import execution_basis_schema as schema
from app.core import execution_schema, sqlite_migrations
from app.db.models.execution_basis import BasisBase


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "basis.db"
    sqlite_migrations.migrate(path, initialize=True, apply=True)
    execution_schema.migrate(path, apply=True)
    return path


def test_inspect_is_read_only_and_apply_is_additive_noop(database):
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    assert schema.migrate(database)["status"] == "migration_required"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert schema.migrate(database, apply=True) == dict(status="ready", issues=[], applied=True)
    assert schema.migrate(database, apply=True) == dict(status="ready", issues=[], applied=False)
    assert execution_schema.migrate(database)["status"] == "ready"


@pytest.mark.parametrize("drift", ["missing_trigger", "extra_trigger", "journal"])
def test_no_implicit_repair_for_schema_drift(database, drift):
    schema.migrate(database, apply=True)
    with closing(sqlite3.connect(database)) as connection:
        if drift == "missing_trigger":
            connection.execute("DROP TRIGGER execution_basis_facts_no_update")
        elif drift == "extra_trigger":
            connection.execute(
                "CREATE TRIGGER extra_basis AFTER INSERT ON execution_basis_facts BEGIN "
                "SELECT 1; END"
            )
        else:
            connection.execute("DROP TRIGGER execution_basis_schema_migrations_no_update")
            connection.execute(
                "UPDATE execution_basis_schema_migrations SET resource_sha256='wrong'"
            )
        connection.commit()
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    assert schema.migrate(database, apply=True)["status"] == "blocked"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_partial_ddl_rolls_back_atomically(database, monkeypatch):
    original = execution_schema.execute_objects

    def fail(connection, definitions):
        if definitions.get("version") == schema.VERSION:
            connection.execute(next(iter(definitions["tables"].values())))
            raise RuntimeError("injected basis migration failure")
        return original(connection, definitions)

    # Create the in-memory reference first; fail only the target transaction.
    reference = schema.reference_database(schema.resource(), sqlite_migrations.baseline())
    monkeypatch.setattr(schema, "reference_database", lambda *_: reference)
    monkeypatch.setattr(execution_schema, "execute_objects", fail)
    with pytest.raises(RuntimeError, match="injected"):
        schema.migrate(database, apply=True)
    with closing(sqlite3.connect(database)) as connection:
        assert not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name LIKE 'execution_basis_%'"
        ).fetchall()


def test_frozen_resource_matches_current_model():
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as connection:
            BasisBase.metadata.create_all(connection)
            actual = execution_schema.objects(connection.connection.driver_connection)
        frozen = schema.resource()
        with closing(schema.reference_database(frozen, sqlite_migrations.baseline())) as reference:
            expected = execution_schema.objects(reference)
        assert len(frozen["triggers"]) == 12
        for name, value in actual.items():
            if value[1] in BasisBase.metadata.tables:
                assert value == expected[name]
    finally:
        engine.dispose()


def test_missing_prerequisite_and_missing_path_do_not_create_ledger(tmp_path):
    path = tmp_path / "empty.db"
    sqlite3.connect(path).close()
    assert schema.migrate(path, apply=True)["status"] == "blocked"
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        schema.migrate(missing, apply=True)
    assert not missing.exists()


def test_unknown_owned_namespace_is_blocked_without_automatic_adoption(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE execution_basis_unregistered (id TEXT)")
        connection.commit()
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    result = schema.migrate(database, apply=True)
    assert result["status"] == "blocked"
    assert "basis_unregistered_object:execution_basis_unregistered" in result["issues"]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_basis_models_do_not_register_in_the_ordinary_application_base():
    from app.db.base import Base

    assert not any(name.startswith("execution_basis_") for name in Base.metadata.tables)
