"""Empty/branch upgrade matrix, byte preservation, failure rollback and exact prices."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from decimal import Decimal

import pytest
from sqlalchemy import Numeric, create_engine, select
from sqlalchemy.dialects.sqlite import dialect
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex, CreateTable

from app.core import sqlite_migrations as migration
from app.db import models  # noqa: F401
from app.db.base import Base
from app.db.models.instrument import Instrument
from app.db.types import ExactNumeric


def legacy(path, *, revision="0015_research_readiness", omit=()):
    resource = migration.baseline()
    with sqlite3.connect(path) as connection:
        for table, statement in resource["tables"].items():
            if table not in omit:
                connection.execute(statement)
        connection.execute("CREATE TABLE alembic_version(version_num TEXT NOT NULL PRIMARY KEY)")
        connection.execute("INSERT INTO alembic_version VALUES(?)", (revision,))
        connection.execute("CREATE TABLE fills(original_amount TEXT, original_bytes BLOB)")
        connection.execute("INSERT INTO fills VALUES(?,?)", ("0.1000000000000000001", b"\x00\xff"))
        connection.execute(
            "INSERT INTO event_store(event_id,event_type,schema_version,source,"
            "partition_key,ts_event,ts_ingest,payload) "
            "VALUES('old','legacy',1,'old','old','2026-01-01','2026-01-01',?)",
            ('{"price":"123.000000000000000001"}',),
        )


def facts(path):
    with sqlite3.connect(path) as connection:
        return (
            connection.execute("SELECT * FROM event_store").fetchall(),
            connection.execute("SELECT * FROM fills").fetchall(),
            connection.execute("SELECT * FROM alembic_version").fetchall(),
        )


def test_frozen_baseline_matches_maintained_model_and_exact_decimal_contract():
    resource = migration.baseline()
    # Keep the original 42-table baseline frozen. The separately migrated
    # review-observation table is an additive, independently checked version.
    assert len(resource["tables"]) == 42
    assert set(Base.metadata.tables) == set(resource["tables"]) | {
        "strategy_signal_review_observation"
    }
    sqlite = dialect()
    # 2026-11-21：`market_candles` 增加 `closed_confirmed_at`（收盘后同值确认证据）。
    # 该列走 `schema_compat` 的 ALTER TABLE 增量升级，**不重写**已冻结的基线资源
    # ——基线代表历史交付的原始结构，改它会让老库升级路径与新建库产生两套"真相"。
    # 因此这里比对的期望 DDL 需要把"基线段 + 迁移增列"合起来看。
    migrated_columns = {"market_candles": {"closed_confirmed_at"}}

    def expected_ddl(table) -> str:
        compiled = str(CreateTable(table).compile(dialect=sqlite)).strip()
        extra = migrated_columns.get(table.name)
        if not extra:
            return compiled
        lines = []
        for line in compiled.splitlines():
            body = line.strip().rstrip(",")
            column_name = body.split(" ", 1)[0] if body else ""
            if column_name in extra:
                continue
            lines.append(line)
        return chr(10).join(lines)

    for table in Base.metadata.sorted_tables:
        if table.name in resource["tables"]:
            assert resource["tables"][table.name] == expected_ddl(table)
        for column in table.columns:
            assert not isinstance(column.type, Numeric), f"binary SQLite affinity: {table}.{column}"
        for index in table.indexes:
            if table.name in resource["tables"]:
                assert resource["indexes"][index.name] == str(
                    CreateIndex(index).compile(dialect=sqlite)
                )
    assert sum(map(len, resource["exact_numeric_columns"].values())) == 86


def test_empty_initialize_exact_prices_repeat_and_readonly_audit(tmp_path):
    path = tmp_path / "new exact database.db"
    result = migration.migrate(path, apply=True, initialize=True)
    assert result["applied"] and result["after"]["status"] == "ready"
    assert len(result["before"]["missing_tables"]) == 42
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    assert not migration.migrate(path)["applied"]
    assert not migration.migrate(path, apply=True)["applied"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    engine = create_engine(f"sqlite:///{path}")
    exact = Decimal("12345678901234567890.123456789012345678")
    try:
        with Session(engine) as session:
            session.add(
                Instrument(
                    instrument_id="precision",
                    venue="test",
                    symbol="P",
                    asset_class="crypto",
                    base_ccy="P",
                    quote_ccy="USDT",
                    settle_ccy="USDT",
                    tick_size=exact,
                    lot_size=Decimal("0.000000000000000001"),
                    contract_multiplier=Decimal("1"),
                    metadata_json={},
                )
            )
            session.commit()
        with Session(engine) as session:
            assert session.scalar(select(Instrument)).tick_size == exact
        with sqlite3.connect(path) as connection:
            assert connection.execute(
                "SELECT tick_size,typeof(tick_size) FROM instruments"
            ).fetchone() == (str(exact), "text")
            assert (
                connection.execute(f"SELECT count(*) FROM {migration.JOURNAL}").fetchone()[0] == 1
            )
            timestamp, storage = connection.execute(
                f"SELECT applied_at_ms,typeof(applied_at_ms) FROM {migration.JOURNAL}"
            ).fetchone()
            assert storage == "integer" and 1_577_836_800_000 < timestamp < 4_102_444_800_000
            assert not connection.execute(
                "SELECT name FROM sqlite_master WHERE name='alembic_version'"
            ).fetchone()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "revision,omit",
    [
        ("0015_research_readiness", ()),
        ("0015_research_readiness", tuple(migration.LEGACY_MISSING["0015_research_readiness"])),
        (
            "0012_volatility_research_shadow",
            tuple(migration.LEGACY_MISSING["0012_volatility_research_shadow"]),
        ),
    ],
)
def test_branch_matrix_adds_missing_tables_preserves_original_facts_and_stamp(
    tmp_path, revision, omit
):
    path = tmp_path / "branch.db"
    legacy(path, revision=revision, omit=omit)
    before = facts(path)
    result = migration.migrate(path)
    assert result["after"]["status"] == "migration_required", result
    assert result["after"]["profile"] == revision
    assert result["after"]["preserved_extra_tables"] == ["fills"]
    assert migration.migrate(path, apply=True)["after"]["status"] == "ready"
    assert facts(path) == before
    assert not migration.migrate(path, apply=True)["applied"]


def test_current_unversioned_orm_schema_is_checked_before_adoption(tmp_path):
    path = tmp_path / "orm.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    assert migration.migrate(path, apply=True)["after"]["status"] == "ready"


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("ALTER TABLE instruments DROP COLUMN tick_size", "missing_column:instruments.tick_size"),
        (
            "CREATE INDEX ix_research_event_partition_known ON event_store(source)",
            "index_definition_conflict:ix_research_event_partition_known",
        ),
        ("UPDATE alembic_version SET version_num='unknown_future'", "unsupported_legacy_revision"),
    ],
)
def test_conflicts_fail_closed_without_any_schema_or_fact_changes(tmp_path, mutation, code):
    path = tmp_path / "conflict.db"
    legacy(path)
    with sqlite3.connect(path) as connection:
        connection.execute(mutation)
    original = path.read_bytes()
    result = migration.migrate(path, apply=True)
    assert not result["applied"] and code in result["after"]["conflicts"]
    assert path.read_bytes() == original


def test_numeric_affinity_requires_separate_data_migration_never_silent_cast(tmp_path):
    path = tmp_path / "binary numeric.db"
    legacy(path)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE instruments")
        ddl = migration.baseline()["tables"]["instruments"].replace(
            "tick_size VARCHAR(96)", "tick_size NUMERIC(38, 18)"
        )
        connection.execute(ddl)
    original = path.read_bytes()
    result = migration.migrate(path, apply=True)
    assert "exact_numeric_storage_required:instruments.tick_size" in result["after"]["conflicts"]
    assert path.read_bytes() == original


@pytest.mark.parametrize("kind", ["required", "foreign_key", "unique", "nullable"])
def test_incompatible_constraints_are_rejected_before_any_ddl(tmp_path, kind):
    path = tmp_path / "constraints.db"
    legacy(path)
    with sqlite3.connect(path) as connection:
        if kind == "required":
            connection.execute("ALTER TABLE instruments ADD COLUMN must_supply TEXT NOT NULL")
            expected = "extra_required_column:instruments.must_supply"
        else:
            connection.execute("DROP TABLE users")
            ddl = migration.baseline()["tables"]["users"]
            if kind == "foreign_key":
                ddl = ddl.replace(
                    "REFERENCES tenants (tenant_id)", "REFERENCES accounts (account_id)"
                )
                expected = "foreign_key_conflict:users"
            elif kind == "unique":
                ddl = ddl.replace(", \n\tCONSTRAINT uq_users_email UNIQUE (email)", "")
                expected = "unique_constraint_missing:users:sqlite_autoindex_users_2"
            else:
                ddl = ddl.replace("password_hash VARCHAR NOT NULL", "password_hash VARCHAR")
                expected = "column_definition_conflict:users.password_hash"
            connection.execute(ddl)
    original = path.read_bytes()
    result = migration.migrate(path, apply=True)
    assert expected in result["after"]["conflicts"], result
    assert path.read_bytes() == original


def test_corrupt_frozen_resource_fails_before_creating_database(tmp_path, monkeypatch):
    monkeypatch.setattr(migration, "RESOURCE_SHA256", "wrong")
    path = tmp_path / "must not exist.db"
    with pytest.raises(ValueError, match="resource_checksum_mismatch"):
        migration.migrate(path, apply=True, initialize=True)
    assert not path.exists()


def test_unknown_partial_database_is_not_adopted(tmp_path):
    path = tmp_path / "partial.db"
    with sqlite3.connect(path) as connection:
        connection.execute(migration.baseline()["tables"]["event_store"])
    original = path.read_bytes()
    result = migration.migrate(path, apply=True)
    assert "unversioned_partial_schema" in result["after"]["conflicts"]
    assert path.read_bytes() == original


def test_apply_ddl_failure_rolls_back_created_tables_indexes_and_journal(tmp_path, monkeypatch):
    path = tmp_path / "rollback.db"
    legacy(path, omit=("volatility_research_snapshots", "volatility_feature_observations"))
    original = path.read_bytes()
    connect = sqlite3.connect

    class FailingConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql.startswith("CREATE INDEX ix_research_metric_event_known"):
                raise sqlite3.OperationalError("injected_ddl_failure")
            return super().execute(sql, *args, **kwargs)

    def inject(database, *args, **kwargs):
        if database != ":memory:":
            kwargs["factory"] = FailingConnection
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(migration.sqlite3, "connect", inject)
    with pytest.raises(sqlite3.OperationalError, match="injected_ddl_failure"):
        migration.migrate(path, apply=True)
    assert path.read_bytes() == original


def test_versioned_schema_drift_and_checksum_mismatch_are_not_repaired_by_restamping(tmp_path):
    path = tmp_path / "drift.db"
    migration.migrate(path, apply=True, initialize=True)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP INDEX ix_research_event_partition_known")
    assert "versioned_schema_drift" in migration.migrate(path, apply=True)["after"]["conflicts"]
    with sqlite3.connect(path) as connection:
        connection.execute(f"UPDATE {migration.JOURNAL} SET resource_sha256='wrong'")
    assert (
        "migration_journal_version_or_checksum_conflict"
        in migration.migrate(path)["after"]["conflicts"]
    )


def test_cli_explicit_new_path_and_no_accidental_database_creation(tmp_path):
    path = tmp_path / "cli database.db"
    command = [sys.executable, "scripts/migrate_sqlite.py", "--database", str(path)]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1 and not path.exists()
    result = subprocess.run([*command, "--initialize", "--apply"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["after"]["status"] == "ready"
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        migration.migrate(path, apply=True, initialize=True)
    assert path.read_bytes() == original
    with pytest.raises(ValueError, match="initialize_requires_apply"):
        migration.migrate(tmp_path / "absent.db", initialize=True)
    assert not (tmp_path / "absent.db").exists()


def test_postgres_exact_type_remains_native_numeric():
    from sqlalchemy.dialects.postgresql import dialect as postgres

    assert str(ExactNumeric(38, 18).compile(dialect=postgres())) == "NUMERIC(38, 18)"
