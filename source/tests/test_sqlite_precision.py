"""Real legacy DDL, minimal rows, typed recovery and every transactional boundary."""

import asyncio
import base64
import gzip
import hashlib
import json
import sqlite3
import struct
import subprocess
import sys
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest

from app.core import sqlite_migrations as baseline
from app.core import sqlite_precision as precision
from app.core import sqlite_precision_archive as archive

FIXTURE = Path(__file__).parent / "fixtures/sqlite_0015_schema.json"


def insert(connection, table, **values):
    """Only a minimal synthetic fixture; no production business row is copied."""
    for _, name, kind, required, default, pk in connection.execute(
        f"PRAGMA table_info({baseline.quoted(table)})"
    ):
        if name in values or not required or default is not None or pk and kind == "INTEGER":
            continue
        values[name] = (
            "{}"
            if kind == "JSON"
            else 0
            if kind in {"INTEGER", "BOOLEAN"}
            else 1.5
            if kind.startswith("NUMERIC")
            else "2026-01-01 00:00:00.123456"
            if kind == "DATETIME"
            else "synthetic"
        )
    connection.execute(
        f"INSERT INTO {baseline.quoted(table)}({','.join(map(baseline.quoted, values))}) "
        f"VALUES({','.join('?' for _ in values)})",
        list(values.values()),
    )


def legacy(path, *, ddl_overrides=None):
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert source["business_rows_copied"] == 0
    with closing(sqlite3.connect(path)) as connection:
        for _, name, _, sql in source["schema_objects"]:
            connection.execute((ddl_overrides or {}).get(name, sql))
        connection.execute("INSERT INTO alembic_version VALUES('0015_research_readiness')")
        insert(connection, "instruments", instrument_id="test", tick_size=0.00000001)
        insert(
            connection,
            "market_candles",
            instrument_id="test",
            candle_id=23,
            open=0.1,
            high=10,
            low=0.000000000000000123,
            close=9.7654321,
            volume=100,
            source="original",
            ts_open="2026-01-01 00:00:00.123456",
        )
        insert(
            connection,
            "market_events",
            event_id="old-market",
            title="Original, 数据",
            published_at="2026-01-01 00:00:00.123456",
            available_at="2026-01-01 01:00:00",
        )
        insert(
            connection,
            "supply_event_calendar_nodes",
            node_id="old-node",
            instrument_id="test",
            created_at="2026-01-01 01:00:00.123456",
        )
        insert(
            connection,
            "event_store",
            event_id="original-fact",
            event_type="original",
            payload='{"price":"1234567890.000000000000000001"}',
        )
        insert(connection, "event_outbox", event_id="original-fact")
        connection.execute(
            "CREATE TABLE opaque_ledger(id TEXT PRIMARY KEY, data BLOB, amount NUMERIC)"
        )
        connection.execute("INSERT INTO opaque_ledger VALUES('original',?,?)", (b"\x00\xff", 0.1))
        connection.commit()
    return path


def _ensure_columns(path):
    """把 schema_compat 的增量列补到旧库上（同步测试里的 async 适配）。"""

    async def _run():
        from sqlalchemy.ext.asyncio import create_async_engine

        from app.core.schema_compat import ensure_schema_compatibility

        engine = create_async_engine(f"sqlite+aiosqlite:///{Path(path).as_posix()}")
        try:
            await ensure_schema_compatibility(engine)
        finally:
            await engine.dispose()

    return _run()


def migrate(path):
    audit = precision.migrate_precision(path, deep_check=True)
    assert audit["data_checked"] and len(audit["plan_id"]) == 64
    result = precision.migrate_precision(path, apply=True, expected_plan_id=audit["plan_id"])
    assert result["status"] == "ready" and result["applied"]
    return result


def raw_rows(connection, table):
    columns = [row[1] for row in connection.execute(f"PRAGMA table_info({baseline.quoted(table)})")]
    return columns, list(
        connection.execute(f"SELECT rowid,* FROM {baseline.quoted(table)} ORDER BY rowid")
    )


def test_actual_legacy_schema_upgrades_without_losing_original_facts_or_storage_bits(tmp_path):
    path = legacy(tmp_path / "legacy with spaces.db")
    with closing(sqlite3.connect(path)) as connection:
        before = {
            table: raw_rows(connection, table)
            for table in (
                "instruments",
                "market_candles",
                "market_events",
                "supply_event_calendar_nodes",
            )
        }
        protected = {
            table: precision.protected_fingerprint(connection, table)
            for table in ("event_store", "event_outbox", "alembic_version", "opaque_ledger")
        }
    original = path.read_bytes()
    audit = precision.migrate_precision(path, deep_check=True)
    assert path.read_bytes() == original
    result = precision.migrate_precision(path, apply=True, expected_plan_id=audit["plan_id"])
    assert result["archive"]["original_values_restorable"]
    assert len(result["tables"]) == 17
    with closing(sqlite3.connect(path)) as connection:
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()
        assert connection.execute("SELECT typeof(open),open FROM market_candles").fetchone() == (
            "text",
            "0.1",
        )
        assert connection.execute(
            "SELECT published_at,available_at FROM market_events"
        ).fetchone() == ("2026-01-01 00:00:00.123456", "2026-01-01 01:00:00")
        for name, expected in protected.items():
            assert (
                precision.protected_fingerprint(
                    connection, name, exclude_archives=name == "event_store"
                )
                == expected
            )
        document = archive.manifest(connection)
        assert isinstance(document["applied_at_ms"], int)
        assert document["precision_origin"].endswith("not_recoverable")
        for table, (fields, rows) in before.items():
            metadata = next(item for item in document["tables"] if item["table"] == table)
            restored = list(
                archive.original_rows(
                    connection, metadata, f"sqlite-precision:{document['plan_id']}"
                )
            )
            assert fields == metadata["columns"]
            assert [archive.row_bytes(rowid, values) for rowid, values in restored] == [
                archive.row_bytes(row[0], row[1:]) for row in rows
            ]
    assert baseline.migrate(path)["after"]["status"] == "ready"
    unchanged = path.read_bytes()
    assert not precision.migrate_precision(path, apply=True)["applied"]
    assert path.read_bytes() == unchanged
    assert (
        precision.migrate_precision(path, verify_archive=True)["archive"]["rows"]
        == result["archive"]["rows"]
    )


@pytest.mark.parametrize(
    "phase",
    [
        "archive_chunk",
        "target_verified",
        "old_table_dropped",
        "table_replaced",
        "baseline_applied",
        "archive_verified",
        "before_commit",
    ],
)
def test_failure_at_each_boundary_rolls_back_archive_ddl_data_and_journal(
    tmp_path, monkeypatch, phase
):
    path = legacy(tmp_path / "rollback.db")
    audit = precision.migrate_precision(path, deep_check=True)
    original = path.read_bytes()

    def fail(current, table=None):
        if current == phase:
            raise RuntimeError("injected_failure")

    monkeypatch.setattr(precision, "checkpoint", fail)
    with pytest.raises(RuntimeError, match="injected_failure"):
        precision.migrate_precision(path, apply=True, expected_plan_id=audit["plan_id"])
    assert path.read_bytes() == original


def test_source_change_between_audit_and_apply_never_commits_wrong_plan(tmp_path):
    path = legacy(tmp_path / "changed.db")
    audit = precision.migrate_precision(path, deep_check=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE market_candles SET close=4.25")
        connection.commit()
    original = path.read_bytes()
    with pytest.raises(ValueError, match="source_plan_changed"):
        precision.migrate_precision(path, apply=True, expected_plan_id=audit["plan_id"])
    assert path.read_bytes() == original


def test_unknown_columns_indexes_views_and_audit_triggers_survive_without_copy_side_effects(
    tmp_path,
):
    path = legacy(tmp_path / "unknown.db")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "ALTER TABLE market_candles ADD COLUMN note TEXT CHECK(note != 'bad,NUMERIC(4,2)')"
        )
        connection.execute("ALTER TABLE market_candles ADD COLUMN original_bytes BLOB")
        connection.execute('ALTER TABLE market_candles ADD COLUMN "ROWID" TEXT')
        connection.execute("UPDATE market_candles SET \"ROWID\"='user-column'")
        connection.execute(
            "UPDATE market_candles SET note=?,original_bytes=?",
            ("KEEP,\n保留 ' ()", b"\x00\xff\x01"),
        )
        connection.execute("CREATE INDEX legacy_note_index ON market_candles(note)")
        connection.execute("CREATE VIEW legacy_projection AS SELECT * FROM market_candles")
        connection.execute("CREATE TABLE copy_audit(id INTEGER)")
        connection.execute(
            "CREATE TRIGGER legacy_copy_audit AFTER INSERT ON market_candles "
            "BEGIN INSERT INTO copy_audit VALUES(NEW.candle_id); END"
        )
        connection.commit()
        original_objects = [
            row for row in precision.objects(connection) if row[1].startswith("legacy_")
        ]
    migrate(path)
    with closing(sqlite3.connect(path)) as connection:
        assert [
            row for row in precision.objects(connection) if row[1].startswith("legacy_")
        ] == original_objects
        assert connection.execute("SELECT count(*) FROM copy_audit").fetchone()[0] == 0
        assert connection.execute(
            "SELECT note,original_bytes FROM legacy_projection"
        ).fetchone() == ("KEEP,\n保留 ' ()", b"\x00\xff\x01")
        insert(
            connection,
            "market_candles",
            instrument_id="test",
            candle_id=24,
            source="new",
            ts_open="2026-01-02 00:00:00",
        )
        assert connection.execute("SELECT id FROM copy_audit").fetchone()[0] == 24


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE INDEX numeric_partial ON market_candles(source) WHERE close > 50",
        "CREATE VIEW numeric_math AS SELECT close+1 AS result FROM market_candles",
        "CREATE TRIGGER numeric_condition AFTER INSERT ON market_candles "
        "WHEN NEW.close>50 BEGIN SELECT 1; END",
    ],
)
def test_unreviewed_numeric_sql_dependencies_fail_before_any_mutation(tmp_path, sql):
    path = legacy(tmp_path / "dependent.db")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(sql)
    original = path.read_bytes()
    with pytest.raises(ValueError, match="numeric_dependency_requires_review"):
        precision.migrate_precision(path, apply=True, expected_plan_id="a" * 64)
    assert path.read_bytes() == original


@pytest.mark.parametrize("value", ["not-a-number", "NaN", "Infinity", b"bad"])
def test_invalid_decimal_source_fails_without_making_it_a_zero_price(tmp_path, value):
    path = legacy(tmp_path / "invalid.db")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE market_candles SET close=?", (value,))
        connection.commit()
    original = path.read_bytes()
    with pytest.raises(ValueError, match="invalid_decimal"):
        precision.migrate_precision(path, deep_check=True)
    assert path.read_bytes() == original


def test_foreign_key_violation_is_not_hidden_by_disabling_checks(tmp_path):
    path = legacy(tmp_path / "orphan.db")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE market_candles SET instrument_id='missing'")
        connection.commit()
    original = path.read_bytes()
    with pytest.raises(ValueError, match="foreign_key_violation"):
        precision.migrate_precision(path, deep_check=True)
    assert path.read_bytes() == original


def test_archive_corruption_is_detected_and_never_reported_as_verified(tmp_path):
    path = legacy(tmp_path / "corrupt.db")
    migrate(path)
    with closing(sqlite3.connect(path)) as connection:
        event_id, payload = connection.execute(
            "SELECT event_id,payload FROM event_store WHERE event_type=? LIMIT 1",
            (archive.CHUNK_EVENT,),
        ).fetchone()
        broken = json.loads(payload)
        broken["sha256"] = "0" * 64
        connection.execute(
            "UPDATE event_store SET payload=? WHERE event_id=?", (json.dumps(broken), event_id)
        )
        connection.commit()
    with pytest.raises(ValueError, match="metadata_mismatch"):
        precision.migrate_precision(path, verify_archive=True)


def test_typed_archive_is_bit_exact_for_reals_and_retains_blob_text_integer_types():
    for value in [
        None,
        2**63 - 1,
        -(2**63),
        0.1,
        -0.0,
        1e-300,
        "0001.200",
        "中文\n,()",
        b"\x00\xff",
    ]:
        result = archive.restored(archive.tagged(value))
        assert type(result) is type(value)
        if isinstance(value, float):
            assert struct.pack(">d", result) == struct.pack(">d", value)
        else:
            assert result == value


def test_cli_rejects_missing_db_missing_plan_and_existing_report_before_writes(tmp_path):
    absent = tmp_path / "absent.db"
    command = [sys.executable, "scripts/migrate_sqlite_precision.py", "--database"]
    missing = subprocess.run([*command, str(absent)], capture_output=True, text=True)
    assert missing.returncode == 1 and not absent.exists()
    path = legacy(tmp_path / "cli.db")
    original = path.read_bytes()
    no_plan = subprocess.run([*command, str(path), "--apply"], capture_output=True, text=True)
    assert no_plan.returncode == 1 and "requires_deep_check_plan_id" in no_plan.stderr
    assert path.read_bytes() == original
    report = tmp_path / "existing.json"
    report.write_text("preserve", encoding="utf-8")
    result = subprocess.run(
        [*command, str(path), "--apply", "--plan-id", "a" * 64, "--report", str(report)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1 and path.read_bytes() == original
    assert report.read_text(encoding="utf-8") == "preserve"


def test_exact_decimal_read_semantics_survive_old_numeric_storage(tmp_path):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from app.db.models.market import MarketCandle

    path = legacy(tmp_path / "reads.db")
    engine = create_engine(f"sqlite:///{path}")
    try:
        # 2026-11-22：ORM 已含 `market_candles.closed_confirmed_at`（收盘后确认
        # 证据），而这里建的是**升级前**的旧 schema。在 migrate 之前用 ORM 读会
        # 直接 `no such column` —— 那不是缺陷，正是"必须先迁移"的证据。
        # 用最简 SQL 读旧字节，确认迁移前后值不变。
        with closing(sqlite3.connect(path)) as connection:
            raw_close = connection.execute("SELECT close FROM market_candles").fetchone()[0]
        before = Decimal(str(raw_close))
        assert before == Decimal("9.7654321")
        migrate(path)
        # 精度迁移只改存储类型；schema 加列（如 closed_confirmed_at）由
        # `ensure_schema_compatibility` 负责，两者职责不同，测试要都执行。
        asyncio.run(_ensure_columns(path))
        with Session(engine) as session:
            assert session.scalar(select(MarketCandle)).close == before
            row = session.scalar(select(MarketCandle))
            row.close = Decimal("0.123456789012345678")
            session.commit()
        with Session(engine) as session:
            assert session.scalar(select(MarketCandle)).close == Decimal("0.123456789012345678")
    finally:
        engine.dispose()


def test_autoincrement_high_water_mark_is_preserved_even_after_deletions(tmp_path):
    source = json.loads(FIXTURE.read_text(encoding="utf-8"))
    ddl = next(row[3] for row in source["schema_objects"] if row[1] == "market_candles")
    ddl = ddl.replace(
        "candle_id INTEGER NOT NULL", "candle_id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT"
    )
    ddl = ddl.replace(", \n\tCONSTRAINT pk_market_candles PRIMARY KEY (candle_id)", "")
    path = legacy(tmp_path / "sequence.db", ddl_overrides={"market_candles": ddl})
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE sqlite_sequence SET seq=1000 WHERE name='market_candles'")
        connection.commit()
    migrate(path)
    with closing(sqlite3.connect(path)) as connection:
        assert (
            connection.execute(
                "SELECT seq FROM sqlite_sequence WHERE name='market_candles'"
            ).fetchone()[0]
            == 1000
        )
        insert(
            connection, "market_candles", instrument_id="test", source="after", ts_open="2026-02-01"
        )
        assert connection.execute("SELECT max(candle_id) FROM market_candles").fetchone()[0] == 1001


def test_required_timestamp_is_never_invented_for_existing_null_rows(tmp_path):
    path = legacy(tmp_path / "null-clock.db")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE supply_event_calendar_nodes SET created_at=NULL")
        connection.commit()
    original = path.read_bytes()
    with pytest.raises(ValueError, match="required_value_missing"):
        precision.migrate_precision(path, deep_check=True)
    assert path.read_bytes() == original


def test_multiple_archive_chunks_restore_all_rows_without_full_table_in_memory(
    tmp_path, monkeypatch
):
    path = legacy(tmp_path / "chunked.db")
    monkeypatch.setattr(archive, "MAX_RAW", 8192)
    with closing(sqlite3.connect(path)) as connection:
        for index in range(100, 150):
            insert(
                connection,
                "market_candles",
                instrument_id="test",
                candle_id=index,
                source=f"original-{index}",
                ts_open="2026-01-01",
                close=index + 0.1,
            )
        connection.commit()
    result = migrate(path)
    with closing(sqlite3.connect(path)) as connection:
        document = archive.manifest(connection)
        table = next(row for row in document["tables"] if row["table"] == "market_candles")
        assert len(table["chunks"]) > 1
        assert table["rows"] == 51
        assert all(chunk["raw_bytes"] <= 8192 for chunk in table["chunks"])
        assert archive.verify_archive(connection)["rows"] == result["archive"]["rows"]


def test_manifest_corruption_is_rejected_even_on_repeat_apply(tmp_path):
    path = legacy(tmp_path / "manifest.db")
    migrate(path)
    with closing(sqlite3.connect(path)) as connection:
        event_id, raw = connection.execute(
            "SELECT event_id,payload FROM event_store WHERE event_type=?",
            (archive.MANIFEST_EVENT,),
        ).fetchone()
        payload = json.loads(raw)
        payload["applied_at_ms"] += 1
        connection.execute(
            "UPDATE event_store SET payload=? WHERE event_id=?", (json.dumps(payload), event_id)
        )
        connection.commit()
    with pytest.raises(ValueError, match="manifest_invalid"):
        precision.migrate_precision(path, apply=True)


def test_unknown_source_schema_never_becomes_accepted_by_precision_upgrade(tmp_path):
    path = legacy(tmp_path / "unknown-source.db")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("UPDATE alembic_version SET version_num='unknown'")
        connection.commit()
    original = path.read_bytes()
    with pytest.raises(ValueError, match="source_profile_unsupported"):
        precision.migrate_precision(path, apply=True, expected_plan_id="a" * 64)
    assert path.read_bytes() == original


def test_archived_rows_reconstruct_original_sqlite_storage_under_original_ddl(tmp_path):
    path = legacy(tmp_path / "restore.db")
    migrate(path)
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(":memory:")) as restored:
        document = archive.manifest(source)
        for _, _, _, sql in document["source_schema"]:
            restored.execute(sql)
        migration_id = f"sqlite-precision:{document['plan_id']}"
        for table in document["tables"]:
            fields = [table["rowid_alias"], *table["columns"]]
            statement = (
                f"INSERT INTO {baseline.quoted(table['table'])}"
                f"({','.join(map(baseline.quoted, fields))}) "
                f"VALUES({','.join('?' for _ in fields)})"
            )
            for rowid, values in archive.original_rows(source, table, migration_id):
                restored.execute(statement, (rowid, *values))
            sha = hashlib.sha256()
            for row in precision.records(
                restored, table["table"], table["columns"], table["rowid_alias"]
            ):
                sha.update(archive.row_bytes(row[0], row[1:]))
            assert sha.hexdigest() == table["source_sha256"]


def test_corrupt_compressed_archive_has_a_bounded_decompression_limit(tmp_path):
    path = legacy(tmp_path / "gzip-bound.db")
    migrate(path)
    with closing(sqlite3.connect(path)) as connection:
        document = archive.manifest(connection)
        table = next(row for row in document["tables"] if row["chunks"])
        chunk = table["chunks"][0]
        raw = b"x" * (archive.MAX_RAW + 1)
        chunk["raw_bytes"] = len(raw)
        chunk["sha256"] = hashlib.sha256(raw).hexdigest()
        payload = {key: value for key, value in chunk.items() if key != "event_id"}
        payload["gzip_base64"] = base64.b64encode(gzip.compress(raw)).decode()
        connection.execute(
            "UPDATE event_store SET payload=? WHERE event_id=?",
            (json.dumps(payload), chunk["event_id"]),
        )
        with pytest.raises(ValueError, match="chunk_corrupt"):
            list(
                archive.original_rows(connection, table, f"sqlite-precision:{document['plan_id']}")
            )
