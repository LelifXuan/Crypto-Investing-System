"""Find a **real, certified historical** point-in-time where the workspace
publishes an opportunity carrying a verifiable structure target.

Why this exists: CONTRACTS C56/G14 forbids inventing targets. The one production
``tw_judgment`` (btc daily, 2026-11-21) has ``trigger.target = null`` and
``blocked_reasons`` = ``no_verifiable_target`` — the page correctly refuses to
open the plan form. To exercise the plan/budget chain the allowed way the
contract names is a **certified historical** sample: replay real archived
closed candles only.

This script is read-only. It walks the archived daily bars of BTC from the
production database (opened ``mode=ro``), rebuilds the workspace through the
same point-in-time chain the API uses (``assemble_archive_history`` →
``build_workspace_from_history``), and reports the cutoffs whose published
opportunity has a non-null target and no geometry blockers.

Usage::

    python scripts/find_real_plan_sample_20261122.py \
        --source runtime/data/trading_system.db --instrument btc-usdt-perp
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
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
    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as connection:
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--instrument", default="btc-usdt-perp")
    parser.add_argument("--horizon", default="daily", choices=sorted(INTERVAL_BY_HORIZON))
    args = parser.parse_args()

    import sys

    sys.path.insert(0, str(ROOT))

    from app.schemas.trading_workspace import Instrument, Market
    from app.services.trading_workspace.history_assembly import (
        INTEGRITY_REASON_CODES,
        HistoryAssemblyError,
        HistorySeriesIdentity,
        assemble_archive_history,
        build_workspace_from_history,
        closed_rows_for_workspace,
    )
    from app.services.trading_workspace.profiles import get_profile
    from app.services.trading_workspace.service import ServiceInputError, evaluate_workspace

    interval = INTERVAL_BY_HORIZON[args.horizon]
    profile_id = {"daily": "crypto_daily", "weekly": "crypto_weekly", "h4": "crypto_h4"}[
        args.horizon
    ]
    profile = get_profile(profile_id)

    raw = load_closed_rows(args.source, args.instrument, interval)
    print(f"archived {interval} rows: {len(raw)}")

    identity = HistorySeriesIdentity(
        instrument_id=args.instrument,
        bar_interval=interval,
        asset="BTC",
        product="linear_perp",
        quote_currency="USDT",
        venue="GATEIO",
    )
    instrument = Instrument(
        instrument_id=args.instrument,
        market=Market.CRYPTO,
        asset="BTC",
        venue="GATEIO",
        product="linear_perp",
        quote_currency="USDT",
        settle_currency="USDT",
        multiplier=1,
        tick_size="0.1",
        lot_size="0.001",
        calendar_id="crypto-24x7",
        valid_from=datetime(2020, 1, 1, tzinfo=UTC),
    )

    duration = timedelta(days=1) if interval == "1d" else timedelta(hours=4)
    # Walk forward over **receive** time, not bar-close time.
    #
    # 2026-11-22 measured: the whole archive was back-filled in batches (1000 daily
    # bars created on 2026-08-24), so ``created_at`` is far later than the bar's
    # close. Using the close as the point-in-time cutoff makes the assembler raise
    # ``history_received_at_in_future`` for every early bar — which is correct
    # behaviour, and means the only honest cutoffs are the real receive moments.
    receive_points = sorted({row["created_at"] for row in raw if row.get("created_at")})
    hits: list[dict[str, Any]] = []
    scanned = 0
    for cursor in receive_points:
        scanned += 1
        # Only bars that were both closed *and* already archived at this instant.
        window = [
            row
            for row in raw
            if row["ts_open"] + duration <= cursor and row["created_at"] <= cursor
        ]
        if len(window) >= 60:
            # Mirror the production publish chain exactly (see
            # ``_structure_input`` in the endpoint): try the structural bridge
            # first; if it is rejected, fall back to ``evaluate_workspace`` over the
            # verified closed rows. Scanning only the first path reports "0
            # opportunities" for every cutoff — which is what happened on the first
            # run and would have been the wrong conclusion.
            opportunities: list[Any] = []
            try:
                assembly = assemble_archive_history(window, identity=identity, now=cursor)
                outcome = build_workspace_from_history(
                    assembly.history,
                    instrument=instrument,
                    profile=profile,
                    source_refs=[f"{args.instrument}:{interval}"],
                    assembly=assembly,
                )
                opportunities = list(outcome.opportunities)
            except HistoryAssemblyError as error:
                if error.code in INTEGRITY_REASON_CODES:
                    continue
                try:
                    fallback = evaluate_workspace(
                        instrument=instrument,
                        profile=profile,
                        as_of=cursor,
                        candles=closed_rows_for_workspace(
                            window, bar_interval=interval, now=cursor
                        ),
                        source_refs=[f"{args.instrument}:{interval}"],
                    )
                except (HistoryAssemblyError, ServiceInputError):
                    continue
                opportunities = list(fallback.opportunities)
            except Exception:  # noqa: BLE001 — 其他装配失败：该时点无可用样本
                continue
            for opportunity in opportunities:
                trigger = getattr(opportunity, "trigger", None) or {}
                target = (
                    trigger.get("target")
                    if isinstance(trigger, dict)
                    else getattr(trigger, "target", None)
                )
                blocked = list(getattr(opportunity, "blocked_reasons", ()) or ())
                if target is not None and not blocked:
                    hits.append(
                        {
                            "cutoff": cursor.isoformat(),
                            "opportunity_id": getattr(opportunity, "opportunity_id", None),
                            "direction": str(getattr(opportunity, "direction", "")),
                            "target": str(target),
                            "entry_low": str(trigger.get("entry_zone_low")),
                            "entry_high": str(trigger.get("entry_zone_high")),
                        }
                    )

    print(f"receive cutoffs scanned: {scanned}, usable samples: {len(hits)}")
    for hit in hits[:20]:
        print(hit)
    if not hits:
        print("NO cutoff in the archive publishes an opportunity with a verifiable target.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
