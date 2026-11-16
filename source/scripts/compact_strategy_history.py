"""Build a reversible strategy-history candidate; never overwrite the source.

This is an offline preparation tool, not an automatic migration or a database
swap. Both commands operate on a consistent read-only SQLite snapshot. The
candidate must be installed separately after the application is stopped, a
current backup is verified, and the source is rechecked with ``verify``.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import sqlite3
import struct
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.compact_json import MAGIC, decode_json_text, encode_json_text  # noqa: E402

FIELDS = ("evidence_json", "conflict_json", "action_plan_json", "payload_json")


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _logical_json(value: Any) -> str:
    if not isinstance(value, (str, bytes)):
        raise ValueError("strategy_history_unexpected_json_storage")
    if isinstance(value, bytes) and not value.startswith(MAGIC):
        raise ValueError("strategy_history_unknown_blob_encoding")
    return decode_json_text(value)


def _schema(connection: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_schema "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
    ).fetchall()


def _tables(connection: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = connection.execute(
        "SELECT name,sql FROM sqlite_schema WHERE type='table' ORDER BY name"
    ).fetchall()
    if any("VIRTUAL TABLE" in (sql or "").upper() for _, sql in rows):
        raise ValueError("strategy_history_virtual_table_unsupported")
    return [(name, sql or "") for name, sql in rows]


def _table_select(connection: sqlite3.Connection, name: str, definition: str) -> str:
    info = connection.execute(f"PRAGMA table_xinfo({_quote(name)})").fetchall()
    if "WITHOUT ROWID" in definition.upper():
        primary_key = [row[1] for row in sorted(info, key=lambda row: row[5]) if row[5]]
        if not primary_key:
            raise ValueError(f"strategy_history_table_order_unknown:{name}")
        order = ",".join(_quote(column) for column in primary_key)
        return f"SELECT * FROM {_quote(name)} ORDER BY {order}"
    existing = {row[1].lower() for row in info}
    alias = next((item for item in ("rowid", "_rowid_", "oid") if item not in existing), None)
    if not alias:
        raise ValueError(f"strategy_history_rowid_hidden:{name}")
    return f"SELECT {alias},* FROM {_quote(name)} ORDER BY {alias}"


def _digest_value(digest: Any, value: Any) -> None:
    if value is None:
        kind, data = b"n", b""
    elif isinstance(value, int):
        kind, data = b"i", str(value).encode("ascii")
    elif isinstance(value, float):
        kind, data = b"f", struct.pack(">d", value)
    elif isinstance(value, str):
        kind, data = b"s", value.encode("utf-8")
    elif isinstance(value, bytes):
        kind, data = b"b", value
    else:
        raise ValueError("strategy_history_unknown_sqlite_value")
    digest.update(kind + struct.pack(">Q", len(data)))
    digest.update(data)


def verify_snapshot(source: sqlite3.Connection, candidate: sqlite3.Connection) -> dict[str, Any]:
    """Compare every stored cell and rowid, decoding only the four JSON fields."""
    if candidate.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("strategy_history_candidate_integrity_failed")
    if candidate.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("strategy_history_candidate_foreign_key_failed")
    if _schema(source) != _schema(candidate) or _tables(source) != _tables(candidate):
        raise ValueError("strategy_history_schema_mismatch")
    report: dict[str, Any] = {}
    missing = object()
    for name, definition in _tables(source):
        statement = _table_select(source, name, definition)
        left, right = source.execute(statement), candidate.execute(statement)
        if left.description != right.description:
            raise ValueError(f"strategy_history_columns_mismatch:{name}")
        indexes = {
            index
            for index, column in enumerate(left.description)
            if name == "strategy_decision" and column[0] in FIELDS
        }
        if name == "strategy_decision" and len(indexes) != len(FIELDS):
            raise ValueError("strategy_history_required_columns_missing")
        digest = hashlib.sha256()
        count = 0
        for count, pair in enumerate(itertools.zip_longest(left, right, fillvalue=missing), 1):
            old, new = pair
            if old is missing or new is missing or len(old) != len(new):
                raise ValueError(f"strategy_history_row_count_mismatch:{name}")
            for index, (old_value, new_value) in enumerate(zip(old, new, strict=True)):
                if index in indexes:
                    old_value, new_value = _logical_json(old_value), _logical_json(new_value)
                if type(old_value) is not type(new_value) or (
                    struct.pack(">d", old_value) != struct.pack(">d", new_value)
                    if isinstance(old_value, float) and isinstance(new_value, float)
                    else old_value != new_value
                ):
                    raise ValueError(f"strategy_history_value_mismatch:{name}:{count}:{index}")
                _digest_value(digest, old_value)
        report[name] = {"rows": count, "sha256": digest.hexdigest()}
    return report


def _transform(connection: sqlite3.Connection, mode: str) -> dict[str, int]:
    if connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='trigger' AND tbl_name='strategy_decision'"
    ).fetchone():
        raise ValueError("strategy_history_update_trigger_requires_review")
    names = ",".join(_quote(field) for field in FIELDS)
    assignments = ",".join(f"{_quote(field)}=?" for field in FIELDS)
    last_id: int | None = None
    seen = modified = 0
    connection.execute("BEGIN IMMEDIATE")
    try:
        while True:
            condition = "" if last_id is None else "WHERE id > ?"
            arguments = () if last_id is None else (last_id,)
            rows = connection.execute(
                f"SELECT id,{names} FROM strategy_decision {condition} ORDER BY id LIMIT 64",
                arguments,
            ).fetchall()
            if not rows:
                break
            updates = []
            for identifier, *values in rows:
                converted = []
                for value in values:
                    text = _logical_json(value)
                    json.loads(text)  # Reject malformed legacy values instead of concealing them.
                    stored = encode_json_text(text) if mode == "compact" else text
                    if _logical_json(stored) != text:
                        raise ValueError("strategy_history_round_trip_failed")
                    converted.append(stored)
                if tuple(converted) != tuple(values):
                    updates.append((*converted, identifier))
                seen += 1
                last_id = identifier
            connection.executemany(
                f"UPDATE strategy_decision SET {assignments} WHERE id=?", updates
            )
            modified += len(updates)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return {"rows_seen": seen, "rows_reencoded": modified}


def _readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    connection.execute("BEGIN")
    connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()
    return connection


def _reserve(path: Path) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)


def build_candidate(
    source_path: Path, output_path: Path, *, mode: str = "compact"
) -> dict[str, Any]:
    """Write a separate candidate and verify it against a stable source snapshot."""
    if mode not in {"compact", "plain"}:
        raise ValueError("strategy_history_invalid_mode")
    source_path = source_path.resolve(strict=True)
    output_path = output_path.resolve()
    if source_path == output_path:
        raise ValueError("strategy_history_source_is_output")
    work_path = output_path.with_name(output_path.name + ".work")
    created: list[Path] = []
    success = False
    try:
        for path in (output_path, work_path):
            for suffix in ("-journal", "-wal", "-shm"):
                sidecar = Path(str(path) + suffix)
                if sidecar.exists() or sidecar.is_symlink():
                    raise FileExistsError(f"strategy_history_sidecar_exists:{sidecar}")
            _reserve(path)
            created.append(path)
        with closing(_readonly(source_path)) as source, closing(sqlite3.connect(work_path)) as work:
            journal_mode = str(source.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            if journal_mode not in {"wal", "delete"}:
                raise ValueError("strategy_history_journal_mode_unsupported")
            source.backup(work)
            work.execute("PRAGMA journal_mode=DELETE")
            changes = _transform(work, mode)
            work.execute("VACUUM INTO ?", (str(output_path),))
            with closing(sqlite3.connect(output_path)) as prepared:
                actual_mode = prepared.execute(f"PRAGMA journal_mode={journal_mode}").fetchone()[0]
                if actual_mode.lower() != journal_mode:
                    raise ValueError("strategy_history_journal_mode_not_preserved")
            with closing(_readonly(output_path)) as candidate:
                tables = verify_snapshot(source, candidate)
        # No candidate connection remains. Empty WAL/shared-memory files are
        # disposable, but a nonempty journal means the copy is not standalone.
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(str(output_path) + suffix)
            if sidecar.exists():
                if suffix != "-shm" and sidecar.stat().st_size:
                    raise ValueError("strategy_history_candidate_uncheckpointed")
                sidecar.unlink()
        success = True
        return {
            "status": "verified_candidate",
            "mode": mode,
            "source": str(source_path),
            "candidate": str(output_path),
            "source_bytes": source_path.stat().st_size,
            "candidate_bytes": output_path.stat().st_size,
            "journal_mode": journal_mode,
            "changes": changes,
            "tables": tables,
        }
    finally:
        for path in created:
            if success and path == output_path:
                continue
            path.unlink(missing_ok=True)
            for suffix in ("-journal", "-wal", "-shm"):
                Path(str(path) + suffix).unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "verify"))
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--mode", choices=("compact", "plain"), default="compact")
    args = parser.parse_args()
    if args.action == "create":
        result = build_candidate(args.source, args.candidate, mode=args.mode)
    else:
        if args.source.resolve(strict=True) == args.candidate.resolve(strict=True):
            raise ValueError("strategy_history_source_is_candidate")
        with (
            closing(_readonly(args.source)) as source,
            closing(_readonly(args.candidate)) as target,
        ):
            result = {"status": "verified_equal", "tables": verify_snapshot(source, target)}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
