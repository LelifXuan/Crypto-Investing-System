"""Versioned, lossless SQLite encoding for large strategy evidence JSON.

Existing JSON text remains readable. Large values are independently zlib
compressed with an explicit size and SHA-256 of the original UTF-8 bytes.
The application still receives ordinary dictionaries/lists; only SQLite's
on-disk representation changes. PostgreSQL retains its native JSON type.
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from typing import Any

from sqlalchemy import JSON
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator, TypeEngine, UserDefinedType

MAGIC = b"\x00CISJSON\x01"
HEADER = struct.Struct(">Q32s")
MIN_COMPRESS_BYTES = 512
MAX_DOCUMENT_BYTES = 128 * 1024 * 1024


def encode_json_text(text: str) -> str | bytes:
    """Compress when useful while preserving the original JSON text bytes."""
    raw = text.encode("utf-8")
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("strategy_json_document_too_large")
    if len(raw) < MIN_COMPRESS_BYTES:
        return text
    compressed = zlib.compress(raw, level=6)
    encoded = MAGIC + HEADER.pack(len(raw), hashlib.sha256(raw).digest()) + compressed
    return encoded if len(encoded) < len(raw) else text


def decode_json_text(value: str | bytes | memoryview) -> str:
    """Verify length and digest, then return the exact original JSON text."""
    if isinstance(value, str):
        return value
    raw = bytes(value)
    if not raw.startswith(MAGIC):
        return raw.decode("utf-8")
    if len(raw) < len(MAGIC) + HEADER.size:
        raise ValueError("strategy_json_header_truncated")
    expected_length, expected_hash = HEADER.unpack_from(raw, len(MAGIC))
    if expected_length > MAX_DOCUMENT_BYTES:
        raise ValueError("strategy_json_document_too_large")
    decoder = zlib.decompressobj()
    try:
        plain = decoder.decompress(raw[len(MAGIC) + HEADER.size :], expected_length + 1)
    except zlib.error as exc:
        raise ValueError("strategy_json_compression_corrupt") from exc
    if (
        len(plain) != expected_length
        or not decoder.eof
        or decoder.unused_data
        or decoder.unconsumed_tail
        or hashlib.sha256(plain).digest() != expected_hash
    ):
        raise ValueError("strategy_json_integrity_mismatch")
    return plain.decode("utf-8")


class _RawSQLiteJSON(UserDefinedType[Any]):
    """Retain the existing JSON DDL while passing text/blob values through."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "JSON"


class CompactStrategyJSON(TypeDecorator[Any]):
    """SQLite text/blob compatibility without changing the ORM JSON contract."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine:
        return dialect.type_descriptor(_RawSQLiteJSON() if dialect.name == "sqlite" else JSON())

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        if dialect.name != "sqlite":
            return value
        # SQLAlchemy's JSON type stores Python None and JSON.NULL as JSON null,
        # not SQL NULL. Preserve that contract for existing NOT NULL columns.
        if value is JSON.NULL:
            value = None
        # Match SQLAlchemy's default JSON serializer, including escaped lone
        # surrogates that cannot be encoded directly as UTF-8.
        text = json.dumps(value)
        return encode_json_text(text)

    def process_result_value(self, value: Any, dialect: Dialect) -> Any:
        if value is None or dialect.name != "sqlite":
            return value
        return json.loads(decode_json_text(value))
