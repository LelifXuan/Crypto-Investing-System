"""Windows installation safety, using only small throwaway databases."""

import gzip
import hashlib
import os
import sqlite3
from contextlib import closing

import pytest

from scripts import install_compact_history_windows as installer
from scripts.compact_strategy_history import build_candidate

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows ReplaceFileW safety contract")


def _database(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            """
            CREATE TABLE strategy_decision (
                id INTEGER PRIMARY KEY, evidence_json JSON NOT NULL,
                conflict_json JSON NOT NULL, action_plan_json JSON NOT NULL,
                payload_json JSON NOT NULL
            );
            CREATE TABLE facts(id INTEGER PRIMARY KEY, bytes BLOB NOT NULL);
            CREATE TRIGGER facts_no_update BEFORE UPDATE ON facts
                BEGIN SELECT RAISE(ABORT, 'append only'); END;
            """
        )
        value = '{ "证据": "' + "文" * 1000 + '" }'
        connection.execute(
            "INSERT INTO strategy_decision VALUES(?,?,?,?,?)", (1, value, "[]", "{}", value)
        )
        connection.execute("INSERT INTO facts VALUES(?,?)", (1, b"\x00\xff"))
        connection.commit()
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)


def _paths(tmp_path):
    source = tmp_path / "source.db"
    candidate = tmp_path / "candidate.db"
    backup = tmp_path / "backup.db.gz"
    rollback = tmp_path / "rollback.db"
    _database(source)
    build_candidate(source, candidate)
    return source, candidate, backup, rollback


def test_installs_with_exact_verified_backup_and_preserves_rollback(tmp_path):
    source, candidate, backup, rollback = _paths(tmp_path)
    original = source.read_bytes()
    compact = candidate.read_bytes()
    result = installer.install(source, candidate, backup, rollback)
    assert result["status"] == "installed"
    assert result["tables_verified"] == 2 and result["strategy_rows"] == 1
    assert result["source_sha256_before"] == hashlib.sha256(original).hexdigest()
    assert result["source_sha256_after"] == hashlib.sha256(compact).hexdigest()
    assert source.read_bytes() == compact
    assert rollback.read_bytes() == original
    with gzip.open(backup, "rb") as restored:
        assert restored.read() == original
    assert not candidate.exists()
    with closing(sqlite3.connect(source)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            connection.execute("UPDATE facts SET bytes=x'01'")


def test_active_source_is_rejected_without_replacing_anything(tmp_path):
    source, candidate, backup, rollback = _paths(tmp_path)
    original = source.read_bytes()
    with closing(sqlite3.connect(source)) as active:
        active.execute("SELECT count(*) FROM strategy_decision").fetchone()
        with pytest.raises(OSError, match="compact_install_source_in_use"):
            installer.install(source, candidate, backup, rollback)
    assert source.read_bytes() == original
    assert candidate.exists() and not backup.exists() and not rollback.exists()


def test_changed_source_aborts_before_backup(tmp_path):
    source, candidate, backup, rollback = _paths(tmp_path)
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("INSERT INTO facts VALUES(?,?)", (2, b"new fact"))
        connection.commit()
    original = source.read_bytes()
    with pytest.raises(ValueError, match="strategy_history_row_count_mismatch"):
        installer.install(source, candidate, backup, rollback)
    assert source.read_bytes() == original
    assert candidate.exists() and not backup.exists() and not rollback.exists()


def test_uncheckpointed_wal_never_gets_removed(tmp_path):
    source, candidate, backup, rollback = _paths(tmp_path)
    sidecar = source.with_name(source.name + "-wal")
    sidecar.write_bytes(b"uncheckpointed")
    with pytest.raises(ValueError, match="compact_install_uncheckpointed"):
        installer.install(source, candidate, backup, rollback)
    assert sidecar.read_bytes() == b"uncheckpointed"
    assert candidate.exists() and not backup.exists() and not rollback.exists()


def test_candidate_changed_during_backup_does_not_get_installed(tmp_path, monkeypatch):
    source, candidate, backup, rollback = _paths(tmp_path)
    original = source.read_bytes()
    verified_backup = installer._verified_backup

    def change_candidate(*args):
        size = verified_backup(*args)
        with candidate.open("ab") as output:
            output.write(b"changed")
        return size

    monkeypatch.setattr(installer, "_verified_backup", change_candidate)
    with pytest.raises(ValueError, match="compact_install_candidate_changed_since_verification"):
        installer.install(source, candidate, backup, rollback)
    assert source.read_bytes() == original
    assert candidate.exists() and backup.exists() and not rollback.exists()
    with gzip.open(backup, "rb") as restored:
        assert restored.read() == original


def test_backup_failure_never_replaces_source(tmp_path, monkeypatch):
    source, candidate, backup, rollback = _paths(tmp_path)
    original = source.read_bytes()

    def fail_compression(*_args, **_kwargs):
        raise OSError("simulated_backup_failure")

    monkeypatch.setattr(installer.gzip, "GzipFile", fail_compression)
    with pytest.raises(OSError, match="simulated_backup_failure"):
        installer.install(source, candidate, backup, rollback)
    assert source.read_bytes() == original
    assert candidate.exists() and not backup.exists() and not rollback.exists()
    assert not backup.with_name(backup.name + ".partial").exists()


def test_replace_failure_keeps_source_and_restores_its_sidecars(tmp_path, monkeypatch):
    source, candidate, backup, rollback = _paths(tmp_path)
    original = source.read_bytes()
    original_wal = source.with_name(source.name + "-wal")
    original_wal.touch()

    def fail_replace(*_args):
        raise OSError("simulated_replace_failure")

    monkeypatch.setattr(installer, "_atomic_replace", fail_replace)
    with pytest.raises(OSError, match="simulated_replace_failure"):
        installer.install(source, candidate, backup, rollback)
    assert source.read_bytes() == original
    assert original_wal.exists() and original_wal.stat().st_size == 0
    assert candidate.exists() and backup.exists() and not rollback.exists()
    with gzip.open(backup, "rb") as restored:
        assert restored.read() == original
