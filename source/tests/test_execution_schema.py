"""New empty baseline databases only; never copies the user's history database."""

import hashlib
import sqlite3
from contextlib import closing

import pytest

from app.core import execution_schema as migration
from app.core import sqlite_migrations as baseline


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "ledger-migration.db"
    baseline.migrate(path, initialize=True, apply=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("INSERT INTO tenants(tenant_id,name) VALUES('t','Original tenant')")
        connection.execute(
            "INSERT INTO accounts(account_id,tenant_id,venue,base_currency,status) "
            "VALUES('a','t','venue','USDT','ACTIVE')"
        )
        connection.execute(
            "INSERT INTO event_store(event_id,event_type,schema_version,source,"
            "partition_key,ts_event,payload) VALUES('old','original.v1',1,'test','p',"
            "'2026-10-24 00:00:00','{\"original\":\"0.123456789012345678\"}')"
        )
        connection.commit()
    return path


def old_rows(path):
    with closing(sqlite3.connect(path)) as connection:
        return {
            table: connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
            for table in ("tenants", "accounts", "event_store", baseline.JOURNAL)
        }


def test_read_only_plan_does_not_change_database_bytes(database):
    sha = hashlib.sha256(database.read_bytes()).hexdigest()
    assert migration.migrate(database) == dict(
        status="migration_required", issues=[], applied=False
    )
    assert hashlib.sha256(database.read_bytes()).hexdigest() == sha


def test_additive_migration_and_repeat_preserve_original_rows_and_baseline(database):
    before = old_rows(database)
    result = migration.migrate(database, apply=True)
    assert result == dict(status="ready", issues=[], applied=True)
    assert old_rows(database) == before
    assert migration.migrate(database) == dict(status="ready", issues=[], applied=False)
    assert migration.migrate(database, apply=True) == dict(status="ready", issues=[], applied=False)
    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(f"SELECT * FROM {migration.JOURNAL}").fetchall()
        assert len(rows) == 1 and rows[0][:2] == (migration.VERSION, migration.RESOURCE_SHA256)
        assert (
            len(
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger' "
                    "AND name LIKE 'execution_%'"
                ).fetchall()
            )
            == 10
        )


def test_mid_ddl_failure_rolls_back_all_tables_indexes_triggers_and_journal(database, monkeypatch):
    original = old_rows(database)
    execute = migration.execute_objects

    def fail_target(connection, definitions):
        target = connection.execute("PRAGMA database_list").fetchone()[2]
        if target:
            connection.execute(next(iter(definitions["tables"].values())))
            raise RuntimeError("injected after first DDL")
        execute(connection, definitions)

    monkeypatch.setattr(migration, "execute_objects", fail_target)
    with pytest.raises(RuntimeError, match="injected after first DDL"):
        migration.migrate(database, apply=True)
    with closing(sqlite3.connect(database)) as connection:
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'execution_%'"
            ).fetchall()
            == []
        )
    assert old_rows(database) == original


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE VIEW execution_fill_facts AS SELECT 1 AS wrong",
        "CREATE TABLE execution_fill_facts(wrong TEXT)",
    ],
)
def test_existing_name_collision_is_blocked_without_adoption(database, ddl):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(ddl)
        connection.commit()
    before = old_rows(database)
    result = migration.migrate(database, apply=True)
    assert result["status"] == "blocked"
    assert "ledger_object_definition_conflict:execution_fill_facts" in result["issues"]
    assert old_rows(database) == before


def test_missing_guard_is_drift_and_never_silently_repaired(database):
    migration.migrate(database, apply=True)
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("DROP TRIGGER execution_fill_facts_no_update")
        connection.commit()
    result = migration.migrate(database, apply=True)
    assert result["status"] == "blocked"
    assert "ledger_object_missing:execution_fill_facts_no_update" in result["issues"]
    with closing(sqlite3.connect(database)) as connection:
        assert (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='execution_fill_facts_no_update'"
            ).fetchone()
            is None
        )


def test_invalid_resource_fails_before_opening_or_writing(database, tmp_path, monkeypatch):
    corrupt = tmp_path / "bad.json"
    corrupt.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(migration, "RESOURCE", corrupt)
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="resource_checksum_mismatch"):
        migration.migrate(database, apply=True)
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_unversioned_application_schema_is_not_guessed_or_stamped(tmp_path):
    path = tmp_path / "unknown.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE tenants(tenant_id TEXT)")
        connection.commit()
    result = migration.migrate(path, apply=True)
    assert result["status"] == "blocked" and result["issues"] == ["application_baseline_not_ready"]


def test_preexisting_orphan_data_prevents_extension_ddl(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "INSERT INTO accounts(account_id,tenant_id,venue,base_currency,status) "
            "VALUES('orphan','unknown','venue','USDT','ACTIVE')"
        )
        connection.commit()
    with pytest.raises(ValueError, match="existing_foreign_key_violation"):
        migration.migrate(database, apply=True)
    assert migration.migrate(database)["status"] == "migration_required"


def test_frozen_resource_matches_candidate_orm_tables_and_indexes():
    from sqlalchemy.dialects.sqlite import dialect
    from sqlalchemy.schema import CreateIndex, CreateTable

    from app.db.models.execution import LedgerBase

    definitions = migration.resource()
    for table in LedgerBase.metadata.sorted_tables:
        assert (
            str(CreateTable(table).compile(dialect=dialect())) == definitions["tables"][table.name]
        )
        for index in table.indexes:
            assert (
                str(CreateIndex(index).compile(dialect=dialect()))
                == definitions["indexes"][index.name]
            )


@pytest.mark.asyncio
async def test_migrated_database_import_and_read_preserve_original_history(database, monkeypatch):
    from datetime import UTC, datetime
    from decimal import Decimal

    from test_execution_journal import command

    from app.core.config import settings
    from app.core.db import DatabaseManager
    from app.db.models.instrument import Instrument
    from app.services.execution_journal import FillJournalService

    before = old_rows(database)
    assert migration.migrate(database, apply=True)["status"] == "ready"
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{database}")
    manager = DatabaseManager()
    await manager.connect()
    try:
        async with manager.writer_session() as session:
            session.add(
                Instrument(
                    instrument_id="btc",
                    venue="venue",
                    symbol="BTCUSDT",
                    asset_class="PERP",
                    base_ccy="BTC",
                    quote_ccy="USDT",
                    settle_ccy="USDT",
                    tick_size=Decimal("0.1"),
                    lot_size=Decimal("0.001"),
                    contract_multiplier=Decimal("1"),
                )
            )
        cutoff = datetime(2026, 10, 25, tzinfo=UTC)
        service = FillJournalService(manager, "t", actor_id="test-actor", clock=lambda: cutoff)
        request = command()
        receipt = await service.append(request)
        assert (await service.append(request)) == receipt
        rows = await service.list_fills("a", as_of=cutoff)
        assert len(rows) == 1 and rows[0].fill.price == Decimal("100")
        assert rows[0].known_at == cutoff
    finally:
        await manager.disconnect()
    assert old_rows(database) == before
