"""Bounded, verified, read-only historical inputs for native contract OI."""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from app.services.btc_derivatives.archive import NATIVE_OI_SAMPLE_TYPE, DerivativesArchive
from app.services.btc_derivatives.contract_oi_history import TOLERANCE, WINDOW, native_point

logger = logging.getLogger(__name__)
MAX_PARTITIONS = 256
MAX_PARTITION_BYTES = 2 * 1024**2
MAX_TOTAL_BYTES = 32 * 1024**2


def read_native_oi_history(root: Path, current) -> list[dict]:
    targets = [point.clock - WINDOW for row in current if (point := native_point(row))]
    if not targets:
        return []
    root = Path(root).resolve()
    index = root / "archive_index.sqlite3"
    if not index.is_file():
        return []
    # Capture may follow the source clock by the bounded acquisition duration.
    start = min(targets) - TOLERANCE - timedelta(seconds=30)
    end = max(targets) + TOLERANCE + timedelta(minutes=2)
    try:
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            db.row_factory = sqlite3.Row
            partitions = db.execute(
                "SELECT * FROM partitions WHERE underlying='BTC' "
                "AND data_type IN (?, ?) AND captured_at BETWEEN ? AND ? "
                "ORDER BY captured_at, content_hash LIMIT ?",
                (
                    NATIVE_OI_SAMPLE_TYPE,
                    "perp_snapshot_15m",
                    start.isoformat(),
                    end.isoformat(),
                    MAX_PARTITIONS + 1,
                ),
            ).fetchall()
        if len(partitions) > MAX_PARTITIONS:
            raise ValueError("native_oi_archive_partition_budget")
        records, total = [], 0
        for partition in partitions:
            path = (root / partition["relative_path"]).resolve()
            if not path.is_relative_to(root):
                raise ValueError("native_oi_archive_path_invalid")
            with gzip.open(path, "rb") as handle:
                raw = handle.read(MAX_PARTITION_BYTES + 1)
            total += len(raw)
            if len(raw) > MAX_PARTITION_BYTES or total > MAX_TOTAL_BYTES:
                raise ValueError("native_oi_archive_byte_budget")
            envelope = json.loads(raw)
            if not isinstance(envelope, dict) or any(
                envelope.get(key) != partition[key]
                for key in ("provider", "underlying", "data_type", "captured_at")
            ):
                raise ValueError("native_oi_archive_envelope_mismatch")
            rows = envelope.get("records")
            if (
                envelope.get("schema_version") != "derivatives-archive-v1"
                or not isinstance(rows, list)
                or len(rows) != partition["row_count"]
                or any(not isinstance(row, dict) for row in rows)
            ):
                raise ValueError("native_oi_archive_shape_invalid")
            context = json.dumps(
                {key: partition[key] for key in ("provider", "underlying", "data_type")},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            digest = hashlib.sha256(
                context + b"\n" + DerivativesArchive._canonical(rows)
            ).hexdigest()
            if digest != partition["content_hash"]:
                raise ValueError("native_oi_archive_hash_mismatch")
            records.extend({**row, "archive_content_hash": digest} for row in rows)
        return records
    except (OSError, EOFError, ValueError, TypeError, sqlite3.Error) as exc:
        # Fail this comparison scope, not the unrelated current readings. A
        # corrupt omitted partition may contain a conflicting observation.
        logger.warning("native_oi_history_unavailable: %s", exc)
        return []
