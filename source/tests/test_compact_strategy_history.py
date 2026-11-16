"""Exercise offline compression and restoration without touching a live database."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from app.db.compact_json import MAGIC
from scripts.compact_strategy_history import _readonly, build_candidate, verify_snapshot


def _source(path):
    original = '{ "原文" : "' + "历史证据" * 1000 + '", "price": "0.100000000000000001" }'
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            """
            CREATE TABLE strategy_decision (
                id INTEGER PRIMARY KEY, evidence_json JSON NOT NULL,
                conflict_json JSON NOT NULL, action_plan_json JSON NOT NULL,
                payload_json JSON NOT NULL
            );
            CREATE TABLE account_facts (
                id INTEGER PRIMARY KEY, decision_id INTEGER REFERENCES strategy_decision(id),
                payload BLOB NOT NULL
            );
            CREATE TRIGGER account_facts_no_update BEFORE UPDATE ON account_facts
                BEGIN SELECT RAISE(ABORT, 'append only'); END;
            """
        )
        connection.execute(
            "INSERT INTO strategy_decision VALUES(?,?,?,?,?)", (7, original, "[]", "{}", original)
        )
        connection.execute("INSERT INTO account_facts VALUES(?,?,?)", (9, 7, b"\x00\xff"))
        connection.commit()
    return original


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_candidate_and_plain_export_preserve_all_logical_values(tmp_path):
    source, compact, restored = (
        tmp_path / name for name in ("source.db", "compact.db", "plain.db")
    )
    original = _source(source)
    source_hash = _digest(source)
    report = build_candidate(source, compact)
    assert report["status"] == "verified_candidate"
    assert report["changes"] == {"rows_seen": 1, "rows_reencoded": 1}
    assert report["tables"]["strategy_decision"]["rows"] == 1
    assert report["candidate_bytes"] < report["source_bytes"]
    assert _digest(source) == source_hash
    assert not compact.with_name("compact.db.work").exists()
    with closing(sqlite3.connect(compact)) as connection:
        compressed = connection.execute("SELECT evidence_json FROM strategy_decision").fetchone()[0]
        assert compressed.startswith(MAGIC)
        assert connection.execute("SELECT * FROM account_facts").fetchall() == [(9, 7, b"\x00\xff")]
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            connection.execute("UPDATE account_facts SET payload=x'01'")

    restore_report = build_candidate(compact, restored, mode="plain")
    assert restore_report["status"] == "verified_candidate"
    with closing(sqlite3.connect(restored)) as connection:
        row = connection.execute(
            "SELECT evidence_json,payload_json,typeof(evidence_json) FROM strategy_decision"
        ).fetchone()
        assert row == (original, original, "text")
        assert json.loads(row[0])["price"] == "0.100000000000000001"
    with closing(_readonly(source)) as left, closing(_readonly(restored)) as right:
        assert verify_snapshot(left, right)["account_facts"]["rows"] == 1
    assert _digest(source) == source_hash


def test_candidate_preserves_wal_mode_and_is_standalone(tmp_path):
    source, candidate = tmp_path / "source.db", tmp_path / "candidate.db"
    _source(source)
    with closing(sqlite3.connect(source)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    report = build_candidate(source, candidate)
    assert report["journal_mode"] == "wal"
    assert not candidate.with_name("candidate.db-wal").exists()
    assert not candidate.with_name("candidate.db-shm").exists()
    with closing(sqlite3.connect(candidate)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_verify_detects_changed_facts_even_when_json_still_valid(tmp_path):
    source, candidate = tmp_path / "source.db", tmp_path / "candidate.db"
    _source(source)
    build_candidate(source, candidate)
    with closing(sqlite3.connect(candidate)) as connection:
        connection.execute("UPDATE strategy_decision SET conflict_json=?", ('["changed"]',))
        connection.commit()
    with closing(_readonly(source)) as left, closing(_readonly(candidate)) as right:
        with pytest.raises(ValueError, match="strategy_history_value_mismatch"):
            verify_snapshot(left, right)


def test_corrupt_source_fails_without_creating_candidate(tmp_path):
    source, candidate = tmp_path / "source.db", tmp_path / "candidate.db"
    _source(source)
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("UPDATE strategy_decision SET evidence_json=?", (b"unknown",))
        connection.commit()
    source_hash = _digest(source)
    with pytest.raises(ValueError, match="strategy_history_unknown_blob_encoding"):
        build_candidate(source, candidate)
    assert _digest(source) == source_hash
    assert not candidate.exists()
    assert not candidate.with_name("candidate.db.work").exists()


def test_existing_output_or_sidecar_is_never_overwritten_or_removed(tmp_path):
    source, candidate = tmp_path / "source.db", tmp_path / "candidate.db"
    _source(source)
    candidate.write_bytes(b"owner output")
    with pytest.raises(FileExistsError):
        build_candidate(source, candidate)
    assert candidate.read_bytes() == b"owner output"
    candidate.unlink()
    sidecar = tmp_path / "candidate.db.work-wal"
    sidecar.write_bytes(b"owner sidecar")
    with pytest.raises(FileExistsError, match="strategy_history_sidecar_exists"):
        build_candidate(source, candidate)
    assert sidecar.read_bytes() == b"owner sidecar"
    assert not candidate.exists()


def test_decision_update_triggers_are_not_disabled_for_migration(tmp_path):
    source, candidate = tmp_path / "source.db", tmp_path / "candidate.db"
    _source(source)
    with closing(sqlite3.connect(source)) as connection:
        connection.execute(
            "CREATE TRIGGER preserve_decision BEFORE UPDATE ON strategy_decision "
            "BEGIN SELECT RAISE(ABORT, 'preserve'); END"
        )
        connection.commit()
    source_hash = _digest(source)
    with pytest.raises(ValueError, match="strategy_history_update_trigger_requires_review"):
        build_candidate(source, candidate)
    assert _digest(source) == source_hash
    assert not candidate.exists()
