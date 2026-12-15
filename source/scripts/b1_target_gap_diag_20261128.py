"""B1/PD1a 目标缺口诊断（2026-11-28）：日线/4h 机会为何缺可核验目标。

对归档历史逐时点重扫（与 find_real_plan_sample_20261122.py 同一 PIT 口径），
找到第一个被 ``no_verifiable_target`` 阻断的机会，dump：
- 评估的锚点/几何/条件明细（target_available 的失败说明）；
- 结构桥在 as_of 时点的全部已确认位（kind/price/confirmed_at_index）；
- 桥接审计的 anchors 与 dropped（谁被排除、为何）。

只读生产库；不写库、不抓源。输出到 stdout。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

INTERVAL_BY_HORIZON = {"daily": "1d", "h4": "4h", "weekly": "1w"}


def _aware(value: Any) -> datetime:
    if isinstance(value, datetime):
        stamp = value
    else:
        stamp = datetime.fromisoformat(str(value).replace(" ", "T").replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def load_closed_rows(database: Path, instrument_id: str, interval: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT instrument_id, timeframe, ts_open, open, high, low, close, volume, source,"
            " created_at, closed_confirmed_at FROM market_candles"
            " WHERE instrument_id = ? AND timeframe = ? ORDER BY ts_open",
            (instrument_id, interval),
        ).fetchall()
    loaded = []
    for row in rows:
        record = dict(row)
        record["ts_open"] = _aware(record["ts_open"])
        for key in ("created_at", "closed_confirmed_at"):
            if record.get(key) is not None:
                record[key] = _aware(record[key])
        loaded.append(record)
    return loaded


def _known_window(raw, cursor):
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
    parser.add_argument("--max-found", type=int, default=2)
    args = parser.parse_args()

    sys.path.insert(0, str(ROOT))

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.api.v1.endpoints.trading_workspace import _history_identity
    from app.db.models.instrument import Instrument
    from app.services.trading_workspace.history_assembly import (
        HistoryAssemblyError,
        assemble_archive_history,
        build_workspace_from_history,
    )
    from app.services.trading_workspace.profiles import get_profile, map_catalog_instrument

    database = args.source.resolve()
    engine = create_engine(
        "sqlite://", creator=lambda: sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    )
    try:
        with Session(engine) as session:
            mapped = map_catalog_instrument(session.get(Instrument, args.instrument))
            instrument = mapped.instrument
    finally:
        engine.dispose()
    assert instrument is not None and instrument.market.value == "crypto"

    interval = INTERVAL_BY_HORIZON[args.horizon]
    profile = get_profile(f"crypto_{args.horizon}")
    raw = load_closed_rows(database, args.instrument, interval)
    now = datetime.now(UTC)
    stamps = set()
    for r in raw:
        for k in ("created_at", "closed_confirmed_at"):
            stamp = r.get(k)
            if stamp is not None and stamp <= now:
                stamps.add(stamp)
    cutoffs = sorted(stamps)
    found = 0
    for cursor in cutoffs:
        window = _known_window(raw, cursor)
        if not window or instrument.valid_from > cursor:
            continue
        try:
            identity = _history_identity(instrument, interval)
            assembly = assemble_archive_history(window, identity=identity, now=cursor)
            outcome = build_workspace_from_history(
                assembly.history,
                instrument=instrument,
                profile=profile,
                source_refs=[f"{args.instrument}:{interval}"],
                assembly=assembly,
            )
        except HistoryAssemblyError as exc:
            print(f"[skip] {cursor.isoformat()} {exc.code}")
            continue
        for opportunity in outcome.workspace.opportunities:
            if not any("no_verifiable_target" in reason for reason in opportunity.blocked_reasons):
                continue
            found += 1
            print("=" * 72)
            print(
                f"cutoff: {cursor.isoformat()}  setup: {opportunity.setup}"
                f" {opportunity.direction}  state: {opportunity.state}"
            )
            print(f"  trigger: {opportunity.trigger}")
            print(f"  invalidation: {opportunity.invalidation}")
            evaluation = next(
                (
                    ev
                    for ev in outcome.workspace.evaluations
                    if ev.setup == opportunity.setup and ev.direction == opportunity.direction
                ),
                None,
            )
            if evaluation is None:
                print("  (no matching evaluation)")
                continue
            geom = evaluation.geometry
            if geom is not None:
                print(f"  entry zone: {geom.entry_zone_low} .. {geom.entry_zone_high}")
                print(f"  protective: {geom.protective_stop}")
            anchor = evaluation.anchor
            if anchor is not None:
                print(
                    f"  candidate anchor: kind={anchor.kind.value} price={anchor.price}"
                    f" confirmed_at_index={anchor.confirmed_at_index}"
                )
            cond = next((c for c in evaluation.conditions if c.name == "target_available"), None)
            if cond is not None:
                print(f"  target_available: {cond.status.value} — {cond.detail}")
            bridge = outcome.bridge
            print(f"  trend: {bridge.trend.value}  levels ({len(bridge.levels)}):")
            for level in bridge.levels:
                print(
                    f"    {level.kind.value:11s} price={level.price}"
                    f" confirmed_at_index={level.confirmed_at_index}"
                )
            print(f"  bridge anchors ({len(bridge.anchors)}), dropped ({len(bridge.dropped)}):")
            for record in bridge.anchors[-6:]:
                print(
                    f"    anchor kind={record.kind} price={record.price}"
                    f" bar_index={record.bar_index}"
                    f" confirmed_at_index={record.confirmed_at_index}"
                )
            for drop in bridge.dropped[-4:]:
                print(f"    dropped: {drop}")
            if found >= args.max_found:
                return 0
    print(f"total no-target evaluations found: {found}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
