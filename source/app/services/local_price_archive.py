"""Exact local CSV archives in EventStore, separate from venue-specific candles.

No ORM schema adoption, price replacement or execution outbox. The offline writer
owns BEGIN IMMEDIATE through commit/rollback; imports retain original bytes.
"""

import base64
import csv
import gzip
import hashlib
import io
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

VERSION = "local-price-csv-v1"
MANIFEST_EVENT = "research.local_price_archive.v1"
CHUNK_EVENT = "research.local_price_archive_chunk.v1"
CHUNK_BYTES = 4 * 1024 * 1024
MAX_BYTES = 64 * 1024 * 1024
FIELDS = ("Open", "High", "Low", "Close", "Volume")


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def file_spec(name):
    stem = Path(name).stem.lower()
    if stem.startswith(("btc_", "bnb_")):
        asset, interval = stem.split("_", 1)
        timeframe = {
            "15min": "15m",
            "1h": "1h",
            "4h": "4h",
            "24h": "1d",
            "daily": "1d",
            "weekly": "1w",
            "monthly": "1mo",
        }.get(interval)
        if timeframe:
            return {
                "asset": asset.upper(),
                "timeframe": timeframe,
                "timestamp_column": "Timestamp",
                "quote": None,
            }
    if stem == "eth_1h":
        return {
            "asset": "ETH",
            "timeframe": "1h",
            "timestamp_column": "Unix Timestamp",
            "quote": "USD",
        }
    if stem.startswith("ethereum_"):
        return {"asset": "ETH", "timeframe": "1d", "timestamp_column": "Start", "quote": None}
    raise ValueError("unsupported_local_price_file")


def parse_row(row, spec):
    values = [Decimal(row[key]) for key in FIELDS]
    if not all(v.is_finite() for v in values):
        raise ValueError("non_finite_ohlcv")
    o, h, low, close, volume = values
    if min(o, h, low, close) <= 0 or volume < 0 or h < max(o, low, close) or low > min(o, h, close):
        raise ValueError("invalid_ohlcv")
    raw = row[spec["timestamp_column"]]
    if spec["timestamp_column"] == "Start":
        stamp = int(datetime.fromisoformat(raw).replace(tzinfo=timezone.utc).timestamp()) * 1000
    else:
        number = int(raw)
        stamp = number if number >= 100_000_000_000 else number * 1000
    if stamp < 0 or stamp >= 10**14:
        raise ValueError("invalid_timestamp")
    return {
        "timestamp_ms": stamp,
        **{key.lower(): str(v) for key, v in zip(FIELDS, values, strict=True)},
    }


def price_rows(content, spec):
    for line, row in enumerate(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))), 2):
        try:
            yield line, parse_row(row, spec), None
        except (ValueError, InvalidOperation, KeyError, TypeError):
            yield line, None, "invalid_price_row"


def inspect_file(path):
    path = Path(path)
    if not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("local_archive_size_outside_limit")
    content = path.read_bytes()
    spec = file_spec(path.name)
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    if not set((*FIELDS, spec["timestamp_column"])).issubset(reader.fieldnames or []):
        raise ValueError("local_archive_columns_missing")
    valid = invalid = duplicates = zero = total = 0
    stamps = set()
    errors = []
    for line, row, error in price_rows(content, spec):
        total += 1
        if error:
            invalid += 1
            if len(errors) < 20:
                errors.append({"line": line, "code": error})
            continue
        valid += 1
        zero += Decimal(row["volume"]) == 0
        duplicates += row["timestamp_ms"] in stamps
        stamps.add(row["timestamp_ms"])
    if not valid:
        raise ValueError("local_archive_has_no_valid_prices")
    digest = hashlib.sha256(content).hexdigest()
    identity = hashlib.sha256(encoded([VERSION, spec, digest]).encode()).hexdigest()
    manifest = {
        "archive_id": "local-price:" + identity,
        "formula_version": VERSION,
        "source_name": path.name,
        "source_sha256": digest,
        "source_bytes": len(content),
        "spec": spec,
        "rows": total,
        "valid_rows": valid,
        "invalid_rows": invalid,
        "invalid_examples": errors,
        "duplicate_timestamps": duplicates,
        "zero_volume_rows": zero,
        "first_timestamp_ms": min(stamps),
        "last_timestamp_ms": max(stamps),
        "chunk_count": (len(content) + CHUNK_BYTES - 1) // CHUNK_BYTES,
        "venue": None,
        "product": "unspecified",
        "volume_unit": "unspecified",
        "timestamp_basis": "date_assumed_utc"
        if spec["timestamp_column"] == "Start"
        else "unix_epoch",
        "bar_label": "unspecified",
        "quality": "local_source_unverified",
        "decision_use": "research_archive_not_canonical_market_history",
    }
    return manifest, content


@contextmanager
def archive_connection(database, *, writable=False):
    path = Path(database).resolve(strict=True)
    mode = "rw" if writable else "ro"
    connection = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=30)
    try:
        if not writable:
            connection.execute("PRAGMA query_only=ON")
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_store'"
        ).fetchone():
            raise ValueError("research_event_store_missing")
        yield connection
    finally:
        connection.close()


def append_event(connection, identity, event_type, partition, payload, at):
    old = connection.execute(
        "SELECT event_type,payload FROM event_store WHERE event_id=?", (identity,)
    ).fetchone()
    if old:
        if old[0] != event_type or json.loads(old[1]) != payload:
            raise ValueError("immutable_local_archive_conflict")
        return
    connection.execute(
        "INSERT INTO event_store(event_id,event_type,schema_version,source,partition_key,"
        "idempotency_key,ts_event,ts_ingest,payload,created_at) VALUES(?,?,1,?,?,?,?,?,?,?)",
        (
            identity,
            event_type,
            "local_user_archive",
            partition,
            identity,
            at,
            at,
            encoded(payload),
            at,
        ),
    )


def read_archive(connection, archive_id):
    row = connection.execute(
        "SELECT payload FROM event_store WHERE event_id=? AND event_type=?",
        (archive_id, MANIFEST_EVENT),
    ).fetchone()
    if not row:
        raise ValueError("local_archive_not_found")
    manifest = json.loads(row[0])
    expected = (
        "local-price:"
        + hashlib.sha256(
            encoded([VERSION, manifest["spec"], manifest["source_sha256"]]).encode()
        ).hexdigest()
    )
    if (
        expected != archive_id
        or manifest["archive_id"] != archive_id
        or manifest["formula_version"] != VERSION
        or manifest["spec"] != file_spec(manifest["source_name"])
        or not 0 < manifest["source_bytes"] <= MAX_BYTES
    ):
        raise ValueError("local_archive_manifest_corrupt")
    count = manifest["chunk_count"]
    if not 1 <= count <= 16:
        raise ValueError("invalid_local_archive_chunk_count")
    parts = []
    for index in range(count):
        row = connection.execute(
            "SELECT payload FROM event_store WHERE event_id=? AND event_type=?",
            (f"{archive_id}:chunk:{index}", CHUNK_EVENT),
        ).fetchone()
        if row is None:
            raise ValueError("local_archive_chunk_missing")
        payload = json.loads(row[0])
        if len(payload["gzip_base64"]) > 6 * 1024 * 1024:
            raise ValueError("local_archive_chunk_size_invalid")
        packed = base64.b64decode(payload["gzip_base64"], validate=True)
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
            part = stream.read(CHUNK_BYTES + 1)
        if len(part) > CHUNK_BYTES or hashlib.sha256(part).hexdigest() != payload["sha256"]:
            raise ValueError("local_archive_chunk_corrupt")
        parts.append(part)
    content = b"".join(parts)
    if (
        len(content) != manifest["source_bytes"]
        or hashlib.sha256(content).hexdigest() != manifest["source_sha256"]
    ):
        raise ValueError("local_archive_source_hash_mismatch")
    return manifest, content


def import_file(database, path, *, apply=False):
    manifest, content = inspect_file(path)
    if not apply:
        return {**manifest, "status": "audit_only"}
    with archive_connection(database, writable=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            exists = connection.execute(
                "SELECT 1 FROM event_store WHERE event_id=?", (manifest["archive_id"],)
            ).fetchone()
            if exists:
                old, _ = read_archive(connection, manifest["archive_id"])
                if (
                    old["spec"] != manifest["spec"]
                    or old["source_sha256"] != manifest["source_sha256"]
                ):
                    raise ValueError("immutable_local_archive_conflict")
            else:
                at = datetime.now(timezone.utc).isoformat()
                for index, offset in enumerate(range(0, len(content), CHUNK_BYTES)):
                    part = content[offset : offset + CHUNK_BYTES]
                    payload = {
                        "sha256": hashlib.sha256(part).hexdigest(),
                        "gzip_base64": base64.b64encode(gzip.compress(part, mtime=0)).decode(),
                    }
                    append_event(
                        connection,
                        f"{manifest['archive_id']}:chunk:{index}",
                        CHUNK_EVENT,
                        manifest["archive_id"],
                        payload,
                        at,
                    )
                append_event(
                    connection,
                    manifest["archive_id"],
                    MANIFEST_EVENT,
                    "local-price:" + manifest["spec"]["asset"],
                    manifest,
                    at,
                )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    return {**manifest, "status": "already_imported" if exists else "imported"}
