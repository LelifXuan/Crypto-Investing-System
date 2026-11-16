"""Real ORM SQL must seek SQLite indexes, and old-schema upgrades preserve facts."""

import hashlib
import json
import sqlite3
import subprocess
import sys
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, event, insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateIndex, CreateTable
from test_research_evidence import NOW, fact

from app.core.research_schema import ensure_research_indexes
from app.core.schema_compat import ensure_schema_compatibility
from app.db.models.eventing import RESEARCH_QUERY_INDEXES, EventStore, indexed_event_text
from app.db.models.market import PageSnapshotCache
from app.repositories.research_repository import ResearchRepository
from scripts.migrate_research_indexes import migrate, status


def legacy_database(path):
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        connection.execute(CreateTable(EventStore.__table__))
    engine.dispose()


def content_hash(connection):
    return hashlib.sha256(
        json.dumps(
            connection.exec_driver_sql("SELECT * FROM event_store ORDER BY event_id").all(),
            default=list,
        ).encode()
    ).hexdigest()


def test_index_upgrade_old_schema_preserves_facts_and_is_repeatable(tmp_path):
    path = tmp_path / "old schema with spaces.db"
    legacy_database(path)
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        connection.execute(
            insert(EventStore),
            [
                {
                    "event_id": "legacy",
                    "event_type": "legacy",
                    "schema_version": 1,
                    "source": "legacy",
                    "partition_key": "legacy",
                    "ts_event": NOW,
                    "ts_ingest": NOW,
                    "payload": {"amount": "100.1234567890123456789"},
                }
            ],
        )
        before = content_hash(connection)
    assert set(migrate(path)["after"].values()) == {"missing"}
    assert set(migrate(path, apply=True)["after"].values()) == {"ready"}
    assert set(migrate(path, apply=True)["before"].values()) == {"ready"}
    with engine.connect() as connection:
        assert content_hash(connection) == before
        assert (
            connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE name='alembic_version'"
            ).first()
            is None
        )
    engine.dispose()


def test_conflicting_index_never_drops_existing_or_mutates_schema(tmp_path):
    path = tmp_path / "conflict.db"
    legacy_database(path)
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE INDEX ix_research_metric_event_known ON event_store(source)"
        )
    assert "conflicting_definition" in migrate(path)["after"].values()
    with pytest.raises(ValueError, match="definition_conflict"):
        migrate(path, apply=True)
    with engine.connect() as connection:
        names = (
            connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='index'")
            .scalars()
            .all()
        )
        assert "ix_research_event_partition_known" not in names
    engine.dispose()


def test_second_index_failure_rolls_back_first_ddl(tmp_path):
    path = tmp_path / "rollback.db"
    legacy_database(path)
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "before_cursor_execute")
    def fail_second(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("CREATE INDEX ix_research_metric_event_known"):
            raise ValueError("injected_ddl_failure")

    with pytest.raises(ValueError, match="injected_ddl_failure"), engine.begin() as connection:
        ensure_research_indexes(connection)
    with engine.connect() as connection:
        assert not connection.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE name='ix_research_event_partition_known'"
        ).first()
    engine.dispose()


def test_json_key_case_difference_is_a_conflict_instead_of_false_ready(tmp_path):
    path = tmp_path / "case-sensitive.db"
    legacy_database(path)
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        ddl = str(CreateIndex(RESEARCH_QUERY_INDEXES[1]).compile(connection))
        assert '$."asset"' in ddl
        connection.exec_driver_sql(ddl.replace('$."asset"', '$."ASSET"'))
    assert "conflicting_definition" in migrate(path)["after"].values()
    with pytest.raises(ValueError, match="definition_conflict"):
        migrate(path, apply=True)
    engine.dispose()


def test_index_checker_does_not_create_missing_file_or_accept_empty_schema(tmp_path):
    with pytest.raises(FileNotFoundError):
        migrate(tmp_path / "missing.db", apply=True)
    path = tmp_path / "empty.db"
    sqlite3.connect(path).close()
    with pytest.raises(ValueError, match="event_store_missing"):
        migrate(path, apply=True)
    assert not (tmp_path / "missing.db").exists()
    with pytest.raises(ValueError, match="unsupported_indexed_event_path"):
        indexed_event_text("asset' OR 1=1")


def test_index_upgrade_cli_defaults_to_read_only_and_has_explicit_apply(tmp_path):
    path = tmp_path / "cli schema with spaces.db"
    legacy_database(path)
    command = [sys.executable, "scripts/migrate_research_indexes.py", "--database", str(path)]
    check = subprocess.run(command, capture_output=True, text=True, check=False)
    assert check.returncode == 2, check.stderr
    assert not json.loads(check.stdout)["applied"]
    apply = subprocess.run([*command, "--apply"], capture_output=True, text=True, check=False)
    assert apply.returncode == 0, apply.stderr
    assert set(json.loads(apply.stdout)["after"].values()) == {"ready"}


async def test_startup_compatibility_installs_missing_indexes_on_existing_table(tmp_path, caplog):
    path = tmp_path / "old-startup.db"
    legacy_database(path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(PageSnapshotCache.__table__.create)
        with caplog.at_level("INFO", logger="uvicorn.error"):
            await ensure_schema_compatibility(engine)
            await ensure_schema_compatibility(engine)
        async with engine.connect() as connection:
            assert set((await connection.run_sync(status)).values()) == {"ready"}
        assert "research-query-indexes-v1 ready" in caplog.text
        assert "created=none" in caplog.text
    finally:
        await engine.dispose()


async def test_captured_orm_queries_use_complete_indexes_without_temp_sort(tmp_path):
    path = tmp_path / "plans.db"
    legacy_database(path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    statements = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT event_store."):
            statements.append((statement, parameters))

    try:
        rows = []
        for i in range(10000):
            f = fact(
                asset="HYPE",
                family="supply",
                source="hyperliquid",
                metric="stock" if i % 7 == 0 else "fill",
                source_event_id=str(i),
                event_time=NOW - timedelta(seconds=i),
                available_at=NOW,
            )
            rows.append(
                {
                    "event_id": f"research:{i:064x}",
                    "event_type": "research.evidence.v1",
                    "schema_version": 1,
                    "source": f.source,
                    "partition_key": "research:HYPE:supply",
                    "ts_event": NOW - timedelta(seconds=i),
                    "ts_ingest": NOW,
                    "payload": f.model_dump(mode="json"),
                }
            )
        async with engine.begin() as connection:
            await connection.execute(insert(EventStore), rows)
        async with sessions() as session:
            await ResearchRepository(session).append_source_attempt(
                "hyperliquid", {"status": "ready", "checked_at": NOW.isoformat()}, at=NOW
            )
            await session.commit()

        async def queries():
            statements.clear()
            async with sessions() as session:
                repo = ResearchRepository(session)
                await repo.facts_as_of(asset="HYPE", family="supply", as_of=NOW, limit=3)
                await repo.latest_metrics(
                    asset="HYPE", source="hyperliquid", metrics=("stock",), as_of=NOW
                )
                await repo.source_attempt_as_of("hyperliquid", as_of=NOW)
                await repo.facts_page(
                    asset="HYPE",
                    family="supply",
                    as_of=NOW,
                    limit=10,
                    after_id="research:" + f"{8000:064x}",
                )
            captured = list(statements)
            async with engine.connect() as connection:
                return [
                    (
                        sql,
                        params,
                        [
                            str(r[-1])
                            for r in (
                                await connection.exec_driver_sql(
                                    "EXPLAIN QUERY PLAN " + sql, params
                                )
                            ).all()
                        ],
                    )
                    for sql, params in captured
                ]

        before = await queries()
        assert any("SCAN event_store" in " ".join(plan) for _, _, plan in before)
        async with engine.begin() as connection:
            await connection.run_sync(ensure_research_indexes)
        after = await queries()
        relevant = [(sql, params, plan) for sql, params, plan in after if "ORDER BY" in sql]
        assert len(relevant) >= 4
        for _sql, _params, plan in relevant:
            assert "USING INDEX ix_research_" in " ".join(plan), plan
            assert not any("TEMP B-TREE" in part for part in plan), plan
        metric = next(
            (sql, params, plan) for sql, params, plan in relevant if "JSON_EXTRACT" in sql
        )
        assert "<expr>=? AND <expr>=?" in " ".join(metric[2])
        assert "HYPE" in metric[1] and "stock" in metric[1]
        assert "HYPE" not in metric[0] and "stock" not in metric[0]
        assert sum('$."asset"' in sql and '$."metric"' in sql for sql, _, _ in relevant) == 1
        # Restoring fresh-model indexes must give the same verified definitions.
        assert len(RESEARCH_QUERY_INDEXES) == 2
    finally:
        await engine.dispose()
