"""Append-only typed row archives in EventStore, with bounded verification."""

import base64
import gzip
import hashlib
import io
import json
import re
import struct
from datetime import datetime, timedelta, timezone

from app.core.sqlite_migrations import RESOURCE_SHA256

VERSION = "sqlite-legacy-precision-v1"
CHUNK_EVENT = "schema.precision_archive_chunk.v1"
MANIFEST_EVENT = "schema.precision_archive_manifest.v1"
MAX_RAW = 4 * 1024 * 1024
MAX_CHUNKS = 4096


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def plan_identity(schema_sha, tables, statistics):
    return digest(
        {
            "formula_version": VERSION,
            "baseline_sha256": RESOURCE_SHA256,
            "source_schema_sha256": schema_sha,
            "tables": [
                {
                    "table": item["table"],
                    "sequence": item["sequence"],
                    "numeric_columns": item["numeric_columns"],
                    "constraints": item["constraints"],
                }
                for item in tables
            ],
            "statistics": statistics,
        }
    )


def tagged(value):
    if value is None:
        return {"t": "null"}
    if type(value) is int:
        return {"t": "integer", "v": str(value)}
    if type(value) is float:
        return {"t": "real", "v": value.hex(), "bits": struct.pack(">d", value).hex()}
    if isinstance(value, str):
        return {"t": "text", "v": value}
    if isinstance(value, bytes):
        return {"t": "blob", "v": base64.b64encode(value).decode()}
    raise ValueError("unsupported_sqlite_archive_value")


def restored(item):
    if not isinstance(item, dict):
        raise ValueError("invalid_sqlite_archive_value")
    kind = item.get("t")
    if kind == "null" and item == {"t": "null"}:
        return None
    value = item.get("v")
    if not isinstance(value, str):
        raise ValueError("invalid_sqlite_archive_value")
    if kind == "integer" and re.fullmatch(r"-?(0|[1-9][0-9]*)", value):
        result = int(value)
        if -(2**63) <= result < 2**63:
            return result
    elif kind == "real" and re.fullmatch(r"[0-9a-f]{16}", item.get("bits", "")):
        result = struct.unpack(">d", bytes.fromhex(item["bits"]))[0]
        if result.hex() == value:
            return result
    elif kind == "text":
        return value
    elif kind == "blob":
        return base64.b64decode(value, validate=True)
    raise ValueError("invalid_sqlite_archive_value")


def row_bytes(rowid, values):
    return (encoded([str(rowid), [tagged(value) for value in values]]) + "\n").encode()


def append_event(connection, identity, event_type, payload, at_ms):
    if connection.execute("SELECT 1 FROM event_store WHERE event_id=?", (identity,)).fetchone():
        raise ValueError("immutable_precision_archive_conflict")
    clock = datetime.fromtimestamp(at_ms // 1000, timezone.utc) + timedelta(
        milliseconds=at_ms % 1000
    )
    timestamp = clock.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    connection.execute(
        "INSERT INTO event_store(event_id,event_type,schema_version,source,partition_key,"
        "idempotency_key,ts_event,ts_ingest,payload,created_at) VALUES(?,?,1,?,?,?,?,?,?,?)",
        (
            identity,
            event_type,
            "sqlite_precision_migration",
            "schema:sqlite_precision",
            identity,
            timestamp,
            timestamp,
            encoded(payload),
            timestamp,
        ),
    )


class RowArchive:
    def __init__(self, connection, migration_id, table, at_ms, checkpoint):
        self.connection = connection
        self.migration_id = migration_id
        self.table = table
        self.at_ms = at_ms
        self.checkpoint = checkpoint
        self.pending = bytearray()
        self.rows = 0
        self.chunks = []

    def write(self, line):
        if len(line) > MAX_RAW:
            raise ValueError(f"precision_archive_row_too_large:{self.table}")
        if len(self.pending) + len(line) > MAX_RAW:
            self.flush()
        self.pending.extend(line)
        self.rows += 1

    def flush(self):
        if not self.pending:
            return
        index = len(self.chunks)
        if index >= MAX_CHUNKS:
            raise ValueError("precision_archive_chunk_limit")
        raw = bytes(self.pending)
        metadata = {
            "index": index,
            "table": self.table,
            "migration_id": self.migration_id,
            "raw_bytes": len(raw),
            "rows": self.rows,
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        identity = f"{self.migration_id}:{self.table}:{index}"
        append_event(
            self.connection,
            identity,
            CHUNK_EVENT,
            {
                **metadata,
                "gzip_base64": base64.b64encode(gzip.compress(raw, mtime=0)).decode(),
            },
            self.at_ms,
        )
        self.chunks.append({**metadata, "event_id": identity})
        self.pending.clear()
        self.rows = 0
        self.checkpoint("archive_chunk", self.table)


def manifest(connection):
    rows = connection.execute(
        "SELECT event_id,payload FROM event_store WHERE event_type=?",
        (MANIFEST_EVENT,),
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1 or len(rows[0][1]) > 2 * 1024 * 1024:
        raise ValueError("precision_archive_manifest_conflict")
    identity, raw = rows[0]
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("precision_archive_manifest_invalid")
    if (
        result.get("formula_version") != VERSION
        or result.get("baseline_sha256") != RESOURCE_SHA256
        or not re.fullmatch(r"[0-9a-f]{64}", result.get("plan_id", ""))
        or identity != f"sqlite-precision:{result['plan_id']}:manifest"
        or not 0 < len(result.get("tables", [])) <= 42
        or digest(result.get("source_schema")) != result.get("source_schema_sha256")
        or digest({key: value for key, value in result.items() if key != "manifest_sha256"})
        != result.get("manifest_sha256")
    ):
        raise ValueError("precision_archive_manifest_invalid")
    try:
        statistics = [
            {
                key: table[key]
                for key in ("table", "rows", "raw_bytes", "source_sha256", "target_sha256")
            }
            for table in result["tables"]
        ]
        if (
            plan_identity(result["source_schema_sha256"], result["tables"], statistics)
            != result["plan_id"]
        ):
            raise ValueError("precision_archive_plan_identity_invalid")
    except (KeyError, TypeError):
        raise ValueError("precision_archive_manifest_invalid") from None
    return result


def original_rows(connection, metadata, migration_id):
    chunks = metadata["chunks"]
    if len(chunks) > MAX_CHUNKS:
        raise ValueError("precision_archive_chunk_limit")
    for index, chunk in enumerate(chunks):
        identity = f"{migration_id}:{metadata['table']}:{index}"
        if (
            chunk["event_id"] != identity
            or chunk["index"] != index
            or chunk["table"] != metadata["table"]
            or chunk["migration_id"] != migration_id
        ):
            raise ValueError("precision_archive_chunk_identity_invalid")
        row = connection.execute(
            "SELECT payload FROM event_store WHERE event_id=? AND event_type=?",
            (identity, CHUNK_EVENT),
        ).fetchone()
        if row is None or len(row[0]) > 8 * 1024 * 1024:
            raise ValueError("precision_archive_chunk_missing_or_oversized")
        payload = json.loads(row[0])
        if any(payload.get(key) != value for key, value in chunk.items() if key != "event_id"):
            raise ValueError("precision_archive_chunk_metadata_mismatch")
        packed = payload.get("gzip_base64", "")
        if not isinstance(packed, str) or len(packed) > 6 * 1024 * 1024:
            raise ValueError("precision_archive_chunk_size_invalid")
        with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(packed, validate=True))) as stream:
            raw = stream.read(MAX_RAW + 1)
        if (
            len(raw) > MAX_RAW
            or len(raw) != chunk["raw_bytes"]
            or hashlib.sha256(raw).hexdigest() != chunk["sha256"]
        ):
            raise ValueError("precision_archive_chunk_corrupt")
        lines = raw.splitlines(keepends=True)
        if len(lines) != chunk["rows"]:
            raise ValueError("precision_archive_row_count_mismatch")
        for line in lines:
            record = json.loads(line)
            if not isinstance(record, list) or len(record) != 2 or not isinstance(record[1], list):
                raise ValueError("precision_archive_record_invalid")
            rowid, cells = record
            if not isinstance(rowid, str) or not re.fullmatch(r"-?[0-9]+", rowid):
                raise ValueError("precision_archive_row_identity_invalid")
            if len(cells) != len(metadata["columns"]):
                raise ValueError("precision_archive_columns_mismatch")
            values = tuple(restored(item) for item in cells)
            if row_bytes(int(rowid), values) != line:
                raise ValueError("precision_archive_noncanonical_record")
            yield int(rowid), values


def verify_archive(connection):
    document = manifest(connection)
    if document is None:
        raise ValueError("precision_archive_not_found")
    migration_id = f"sqlite-precision:{document['plan_id']}"
    proof = []
    for table in document["tables"]:
        sha, count = hashlib.sha256(), 0
        for rowid, values in original_rows(connection, table, migration_id):
            sha.update(row_bytes(rowid, values))
            count += 1
        if count != table["rows"] or sha.hexdigest() != table["source_sha256"]:
            raise ValueError("precision_archive_original_hash_mismatch")
        proof.append({"table": table["table"], "rows": count, "source_sha256": sha.hexdigest()})
    return {
        "status": "verified",
        "plan_id": document["plan_id"],
        "tables": proof,
        "rows": sum(table["rows"] for table in proof),
        "original_values_restorable": True,
    }
