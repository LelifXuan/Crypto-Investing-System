"""Build a disposable DB carrying one real published BTC judgment, for the
plan/budget scenario (R2 breakpoint 1).

Why a dedicated script: ``create_verification_db.py`` copies only published page
snapshots, so ``tw_judgment`` is empty there — and ``POST /plans`` requires a
published judgment for the exact ``(opportunity_id, snapshot_id)`` pair. The
``tw_*`` tables are created at runtime by ``publication.ensure_schema()``, not by
``Base.metadata.create_all``, so a naive clone produces empty tables and the
plan endpoint answers ``plan_opportunity_not_published``.

The source database is opened read-only and only these rows are copied:

* ``instruments`` — the instrument catalogue, needed by the workspace contract's
  venue/product/multiplier/calendar identity check;
* ``market_candles`` — a bounded daily window **for the planned instrument only**
  (the opportunity view needs verified closed bars before it publishes anything);
* one ``tw_judgment`` row (the real, already-published BTC daily judgment) plus
  its ``tw_judgment_event`` / ``tw_judgment_tracking`` rows.

Plan tables are deliberately left empty: the scenario must create the first
plan through the real endpoint, not pre-seed it.

Usage::

    python -m scripts.build_plan_scenario_db_20261122 \
        --source runtime/data/trading_system.db --output reports/<dir>/plans.db
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

# Bounded daily window: comfortably above the contract's decision window plus
# SMA/EMA warmup, and far below the production table.
CANDLE_LIMIT = 300
PLANNED_INSTRUMENT = "btc-usdt-perp"
PLANNED_INTERVAL = "1d"


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _columns(connection: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in connection.execute(f"PRAGMA table_info({_quoted(table)})")]


def _copy_table(
    source: sqlite3.Connection,
    destination: sqlite3.Connection,
    *,
    table: str,
    where: str = "",
    params: tuple[object, ...] = (),
) -> int:
    """Clone the table DDL (verbatim, so indexes/constraints match) then copy rows."""
    ddl = source.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if ddl is None or not ddl[0]:
        return 0
    destination.execute(ddl[0])
    columns = _columns(source, table)
    select = f"SELECT {', '.join(_quoted(c) for c in columns)} FROM {_quoted(table)}"
    if where:
        select += f" WHERE {where}"
    rows = source.execute(select, params).fetchall()
    if rows:
        placeholders = ", ".join("?" for _ in columns)
        destination.executemany(
            f"INSERT INTO {_quoted(table)} ({', '.join(_quoted(c) for c in columns)}) "
            f"VALUES ({placeholders})",
            rows,
        )
    return len(rows)


def build_scenario_database(source_path: Path, output_path: Path) -> dict[str, int]:
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing database: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    counts: dict[str, int] = {}
    # read-only: the production database must never be written by verification code
    with closing(sqlite3.connect(f"file:{source_path.as_posix()}?mode=ro", uri=True)) as src:
        src.row_factory = sqlite3.Row
        judgment = src.execute(
            "SELECT judgment_id, snapshot_id FROM tw_judgment ORDER BY published_at DESC LIMIT 1"
        ).fetchone()
        if judgment is None:
            raise SystemExit(
                "No published judgment in the source database; nothing to plan against."
            )
        judgment_id = str(judgment["judgment_id"])

        with closing(sqlite3.connect(output_path)) as dst:
            dst.execute("PRAGMA journal_mode=WAL")
            # Instrument catalogue: the workspace contract rejects an instrument
            # without venue/product/multiplier/calendar identity.
            counts["instruments"] = _copy_table(src, dst, table="instruments")
            # Bounded candle window for the planned instrument only. `candle_id` is
            # a monotonic surrogate, so ordering by it takes the newest rows.
            counts["market_candles"] = _copy_table(
                src,
                dst,
                table="market_candles",
                where=(
                    "candle_id IN (SELECT candle_id FROM market_candles "
                    "WHERE instrument_id = ? AND timeframe = ? "
                    "ORDER BY candle_id DESC LIMIT ?)"
                ),
                params=(PLANNED_INSTRUMENT, PLANNED_INTERVAL, CANDLE_LIMIT),
            )
            counts["tw_judgment"] = _copy_table(
                src, dst, table="tw_judgment", where="judgment_id = ?", params=(judgment_id,)
            )
            counts["tw_judgment_event"] = _copy_table(
                src, dst, table="tw_judgment_event", where="judgment_id = ?", params=(judgment_id,)
            )
            counts["tw_judgment_tracking"] = _copy_table(
                src,
                dst,
                table="tw_judgment_tracking",
                where="judgment_id = ?",
                params=(judgment_id,),
            )
            dst.commit()
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    counts = build_scenario_database(args.source, args.output)
    print(f"Created {args.output}")
    for table, count in counts.items():
        print(f"  {table}: {count} row(s)")
    print("Plan tables intentionally empty; create the plan through POST /plans.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
