"""Import a bundled 6-ETF daily-price CSV into the fund_history cache.

The CSV (e.g. ``HALO_6ETF_daily_prices_20210104_20260805.csv``) carries
per-symbol ``{code}_close`` and ``{code}_volume`` columns plus an ``all_ok``
flag. Each HALO ETF lists at a different date, so symbols are imported
independently: a row where a symbol's close is empty is simply skipped for
that symbol.

Merge semantics (identical to ``EtfHistoryService._merge_points``):
- Bars are keyed by ``trade_date``; importing the same CSV twice is
  idempotent (no duplicate points).
- A date that already exists in the cache keeps its cached bar — the CSV
  only carries close+volume, so it must NOT downgrade an existing bar's
  open/high/low. New dates get ``open/high/low = null``.
- ``coverage_start`` / ``coverage_end`` / ``last_updated`` are recomputed.

The raw CSV is archived to ``runtime/cache/fund_history/source/`` so the
import is reproducible without re-downloading the source file.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sys
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.paths import app_paths  # noqa: E402

CACHE_DIR = app_paths.cache_dir / "fund_history"
SOURCE_DIR = CACHE_DIR / "source"

# The strategy universe is FIXED at 6 ETFs (spec 表1).
HALO_CODES: tuple[str, ...] = ("561560", "159930", "512400", "516950", "512660", "563010")

UTC = timezone.utc


def _read_csv(path: Path) -> dict[str, list[tuple[date, Decimal, Decimal | None]]]:
    """Parse the CSV into per-code (date, close, volume) rows.

    Returns ``{code: [(date, close, volume|None), ...]}`` sorted by date.
    Rows where the code's close is empty are skipped for that code.
    """
    per_code: dict[str, list[tuple[date, Decimal, Decimal | None]]] = {c: [] for c in HALO_CODES}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            day_raw = (row.get("date") or "").strip()
            if not day_raw:
                continue
            d = date.fromisoformat(day_raw[:10])
            for code in HALO_CODES:
                close_raw = (row.get(f"{code}_close") or "").strip()
                if not close_raw:
                    continue  # symbol not yet listed / data gap
                try:
                    close = Decimal(close_raw)
                except InvalidOperation as error:
                    raise ValueError(f"invalid_close:{code}:{d}") from error
                if not close.is_finite() or close <= 0:
                    raise ValueError(f"invalid_close:{code}:{d}")
                vol_raw = (row.get(f"{code}_volume") or "").strip()
                try:
                    volume = Decimal(vol_raw) if vol_raw else None
                except InvalidOperation as error:
                    raise ValueError(f"invalid_volume:{code}:{d}") from error
                if volume is not None and (not volume.is_finite() or volume < 0):
                    raise ValueError(f"invalid_volume:{code}:{d}")
                per_code[code].append((d, close, volume))
    for code in HALO_CODES:
        per_code[code].sort(key=lambda x: x[0])
    return per_code


def _import_code(
    code: str,
    rows: list[tuple[date, Decimal, Decimal | None]],
    *,
    document_sha256: str | None = None,
) -> tuple[int, int]:
    """Merge ``rows`` into ``{code}.json``; returns (added, total)."""
    path = CACHE_DIR / f"{code}.json"
    existing: dict[str, object] = {}
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))

    by_date: dict[str, dict] = {p["date"]: p for p in existing.get("points", [])}
    new_dates = {d.isoformat() for d, _, _ in rows} - by_date.keys()
    if (
        new_dates
        and by_date
        and (
            existing.get("source") != "csv_import"
            or not document_sha256
            or any(p.get("source_document_sha256") != document_sha256 for p in by_date.values())
        )
    ):
        raise ValueError("etf_history_import_source_conflict")
    added = 0
    observed_at = datetime.now(tz=UTC).isoformat()
    for d, close, volume in rows:
        iso = d.isoformat()
        if iso in by_date:
            continue  # keep the cached bar (it has OHLC; CSV is close-only)
        by_date[iso] = {
            "date": iso,
            "open": None,
            "close": str(close),
            "high": None,
            "low": None,
            "volume": str(volume) if volume is not None else None,
            "amount": None,
            "amplitude_pct": None,
            "source": "csv_import",
            "price_adjustment": "unknown",
            "observed_at": observed_at,
        }
        if document_sha256:
            by_date[iso]["source_document_sha256"] = document_sha256
        added += 1

    points = sorted(by_date.values(), key=lambda p: p["date"])
    if not points:
        return 0, 0
    if not added:
        return 0, len(points)

    payload = {
        "code": code,
        "market": existing.get("market", "SH" if code.startswith(("5", "6")) else "SZ"),
        "secid": existing.get("secid", f"1.{code}" if code.startswith(("5", "6")) else f"0.{code}"),
        "name": existing.get("name"),
        "source": existing.get("source", "csv_import"),
        "coverage_start": points[0]["date"],
        "coverage_end": points[-1]["date"],
        "last_updated": datetime.now(tz=UTC).isoformat(),
        "points": points,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return added, len(points)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import a bundled 6-ETF daily-price CSV into the fund_history cache."
    )
    parser.add_argument(
        "--csv",
        type=Path,
        required=True,
        help="Path to the source CSV (date, {code}_close, {code}_volume, ...).",
    )
    args = parser.parse_args()

    if not args.csv.exists():
        print(f"CSV not found: {args.csv}")
        return 2

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(args.csv.read_bytes()).hexdigest()
    archive = SOURCE_DIR / f"{args.csv.stem}-{digest}{args.csv.suffix}"
    if archive.exists():
        if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
            raise ValueError("etf_source_archive_hash_conflict")
    else:
        with args.csv.open("rb") as source, archive.open("xb") as target:
            shutil.copyfileobj(source, target)

    per_code = _read_csv(args.csv)
    total_added = 0
    for code in HALO_CODES:
        added, total = _import_code(code, per_code[code], document_sha256=digest)
        total_added += added
        print(f"{code}: +{added} bars (cache total {total})")
    print(f"archive: {archive}")
    print(f"imported {total_added} new bar(s) across {len(HALO_CODES)} symbols")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
