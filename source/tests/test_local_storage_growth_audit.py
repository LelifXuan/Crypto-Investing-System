"""Storage growth diagnostics must be read-only and correctly count BLOBs."""

import hashlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_local_storage.py"
spec = importlib.util.spec_from_file_location("growth_storage_audit", SCRIPT)
assert spec and spec.loader
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def _database(path):
    first = (
        "2026-10-04 01:02:03",
        '{"证明":"中文"}',
        "[]",
        "{}",
        b"\x00CISJSON\x01abc",
    )
    second = ("2026-09-01 00:00:00", "[]", "[]", "{}", '{"price":"1.234"}')
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE strategy_decision(created_at TEXT,evidence_json JSON, "
            "conflict_json JSON,action_plan_json JSON,payload_json JSON)"
        )
        connection.executemany("INSERT INTO strategy_decision VALUES(?,?,?,?,?)", [first, second])
    expected = sum(
        len(item if isinstance(item, bytes) else item.encode("utf-8"))
        for row in (first, second)
        for item in row[1:]
    )
    return expected


def test_growth_report_counts_text_bytes_and_blob_fields_without_writing(tmp_path):
    path = tmp_path / "active.db"
    expected = _database(path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    result = audit.summarize_db(tmp_path, path, {}, include_strategy_history=True)
    assert result["error"] is None
    history = result["strategy_history"]
    assert history["status"] == "ok" and history["rows"] == 2
    assert history["stored_json_bytes"] == expected and history["blob_fields"] == 1
    assert [entry["month"] for entry in history["months"]] == ["2026-10", "2026-09"]
    assert result["free_page_bytes"] >= 0 and result["wal_bytes"] == 0
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_explicit_database_limits_scan_and_keeps_existing_default_format(tmp_path):
    selected = tmp_path / "selected.db"
    _database(selected)
    (tmp_path / "unrelated.db").write_bytes(b"not sqlite")
    command = [
        sys.executable,
        str(SCRIPT),
        "--repo",
        str(tmp_path),
        "--database",
        str(selected),
        "--strategy-history",
        "--format",
        "json",
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    report = json.loads(result.stdout)
    assert len(report["databases"]) == 1
    assert report["databases"][0]["path"] == str(selected.resolve())
    assert report["databases"][0]["strategy_history"]["rows"] == 2


def test_missing_table_or_database_is_reported_without_creating_files(tmp_path):
    path = tmp_path / "empty.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE other(id INTEGER)")
    result = audit.summarize_db(tmp_path, path, {}, include_strategy_history=True)
    assert result["strategy_history"] == {
        "status": "unavailable",
        "reason": "strategy_decision_table_missing",
    }
    missing = tmp_path / "missing.db"
    assert audit.summarize_db(tmp_path, missing, {})["exists"] is False
    assert not missing.exists()
