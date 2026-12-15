"""Scan real archived candles for plan candidates at recorded receipt cutoffs.

The current archive can reconstruct an opportunity. Certifying its historical
inputs requires the original publication or immutable source bytes.

Usage::

    python scripts/find_real_plan_sample_20261122.py \
        --source runtime/data/trading_system.db --instrument btc-usdt-perp
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

INTERVAL_BY_HORIZON = {"daily": "1d", "weekly": "1w", "h4": "4h"}


def _aware(value: Any) -> datetime:
    """SQLite stores naive UTC; interpret it as UTC (never as local time)."""
    if isinstance(value, datetime):
        stamp = value
    else:
        stamp = datetime.fromisoformat(str(value).replace(" ", "T").replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def load_closed_rows(database: Path, instrument_id: str, interval: str) -> list[dict[str, Any]]:
    """Read archived candles with real ``datetime`` clocks.

    The assembler rejects string timestamps (``candle_timestamp_invalid``), so the
    clock columns are parsed here rather than left as the raw SQLite text.

    ``closed_confirmed_at`` only exists after the application has run its
    ``schema_compat`` migration; a database that was never opened by this build
    does not have it. Selecting it unconditionally made an earlier version of this
    script crash against production — the column list is read first.
    """
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        available = {str(row[1]) for row in connection.execute("PRAGMA table_info(market_candles)")}
        optional = [name for name in ("created_at", "closed_confirmed_at") if name in available]
        columns = ", ".join(
            [
                "instrument_id",
                "timeframe",
                "ts_open",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "source",
                *optional,
            ]
        )
        rows = connection.execute(
            f"SELECT {columns} FROM market_candles "
            "WHERE instrument_id = ? AND timeframe = ? ORDER BY ts_open",
            (instrument_id, interval),
        ).fetchall()
    loaded: list[dict[str, Any]] = []
    for row in rows:
        record = dict(row)
        record["ts_open"] = _aware(record["ts_open"])
        if record.get("created_at") is not None:
            record["created_at"] = _aware(record["created_at"])
        if record.get("closed_confirmed_at") is not None:
            record["closed_confirmed_at"] = _aware(record["closed_confirmed_at"])
        loaded.append(record)
    return loaded


def _known_window(raw: list[dict[str, Any]], cursor: datetime) -> list[dict[str, Any]]:
    # The API selects its latest 240 archive rows before applying closed-bar
    # checks. A later confirmation must never leak into an earlier window.
    window = []
    for row in raw:
        created = row.get("created_at")
        if created is None or created > cursor:
            continue
        confirmed = row.get("closed_confirmed_at")
        window.append(
            {
                **row,
                "closed_confirmed_at": confirmed if confirmed and confirmed <= cursor else None,
            }
        )
    return window[-240:]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--instrument", default="btc-usdt-perp")
    parser.add_argument("--horizon", default="daily", choices=sorted(INTERVAL_BY_HORIZON))
    args = parser.parse_args()

    sys.path.insert(0, str(ROOT))

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.api.v1.endpoints.trading_workspace import _structure_input
    from app.db.models.instrument import Instrument
    from app.services.trading_workspace.history_assembly import (
        INTEGRITY_REASON_CODES,
        HistoryAssemblyError,
        closed_rows_for_workspace,
    )
    from app.services.trading_workspace.profiles import get_profile, map_catalog_instrument
    from app.services.trading_workspace.service import ServiceInputError, evaluate_workspace

    database = args.source.resolve()
    engine = create_engine(
        "sqlite://", creator=lambda: sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    )
    try:
        with Session(engine) as session:
            row = session.get(Instrument, args.instrument)
            if row is None:
                parser.error("instrument missing from source catalog")
            instrument = map_catalog_instrument(row).instrument
            if instrument is None or instrument.market.value != "crypto":
                parser.error("complete crypto instrument identity required")
    finally:
        engine.dispose()

    interval = INTERVAL_BY_HORIZON[args.horizon]
    profile = get_profile(f"crypto_{args.horizon}")
    raw = load_closed_rows(database, args.instrument, interval)
    now = datetime.now(UTC)
    cutoffs = sorted(
        {
            stamp
            for row in raw
            for key in ("created_at", "closed_confirmed_at")
            if (stamp := row.get(key)) is not None and stamp <= now
        }
    )
    counts = Counter()
    blocks = Counter()
    hits = []
    capability_limits = Counter()
    structure_sources = Counter()
    for cursor in cutoffs:
        # Current rows are a reconstruction; authenticating a hit also requires
        # the original publication or the immutable bytes known at this cutoff.
        window = _known_window(raw, cursor)
        if not window or instrument.valid_from > cursor:
            counts["unavailable:history_or_identity"] += 1
            continue
        try:
            result, _ = _structure_input(
                instrument=instrument, profile=profile, interval=interval, rows=window, now=cursor
            )
        except HistoryAssemblyError as exc:
            if exc.code in INTEGRITY_REASON_CODES:
                counts["unavailable:" + exc.code] += 1
                continue
            capability_limits[exc.code] += 1
            try:
                result = evaluate_workspace(
                    instrument=instrument,
                    profile=profile,
                    as_of=cursor,
                    candles=closed_rows_for_workspace(window, bar_interval=interval, now=cursor),
                    source_refs=[f"{instrument.instrument_id}:{interval}"],
                )
            except (HistoryAssemblyError, ServiceInputError) as failure:
                counts["unavailable:" + str(getattr(failure, "code", type(failure).__name__))] += 1
                continue
        structure_sources[result.structure_source] += 1
        counts[
            "evaluated_with_opportunities"
            if result.opportunities
            else "evaluated_without_opportunities"
        ] += 1
        for opportunity in result.opportunities:
            blocks.update(opportunity.blocked_reasons)
            if opportunity.trigger.get("target") is not None and not opportunity.blocked_reasons:
                hits.append(
                    {
                        "cutoff": cursor.isoformat(),
                        "opportunity": opportunity.model_dump(mode="json"),
                    }
                )

    print(
        json.dumps(
            {
                "instrument": args.instrument,
                "horizon": args.horizon,
                "archive_rows": len(raw),
                "first_cutoff": cutoffs[0].isoformat() if cutoffs else None,
                "last_cutoff": cutoffs[-1].isoformat() if cutoffs else None,
                "cutoffs": len(cutoffs),
                "outcomes": counts,
                "blocked_reasons": blocks,
                "structure_sources": structure_sources,
                "capability_limits": capability_limits,
                "candidates_requiring_certification": hits,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
