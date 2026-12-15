"""B2/PD1b 深化一③：关页跟踪与重启续跑（生产 JudgmentTracker 回放认证归档）。

对已冻结的认证周线判断（published-judgment.json），取隔离库中 **as_of 之后已闭合**
的周线（ts_open+7d ≤ now，含判断发布时仍开盘的那根），按生产 ``track_judgment``
逐根回放：触发/止损/目标/失效事件追加、游标推进、终态判定。

幂等二重验证（深化一④组成部分）：
- 同批 K 线立即重放 → applied_bars=0、事件数不变；
- 进程重启后再跑本脚本 → 仍是 0（重启续跑无重复，11-25 口径）。

输出 reports/b2-pd1b-20261128/tracking-summary.json。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

INSTRUMENT = "btc-usdt-perp"
INTERVAL = "1w"
OUT_DIR = ROOT / "reports/b2-pd1b-20261128"


def _parse_ts(text: str) -> datetime:
    stamp = datetime.fromisoformat(str(text).replace(" ", "T").replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def load_closed_after(database: Path, as_of: datetime) -> list[dict[str, Any]]:
    """as_of 之后已闭合的周线（升序）。ts_open + 7d ≤ now 才算闭合。"""
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT ts_open, high, low, close, source FROM market_candles"
            " WHERE instrument_id = ? AND timeframe = ? ORDER BY ts_open",
            (INSTRUMENT, INTERVAL),
        ).fetchall()
    now = datetime.now(UTC)
    out = []
    for row in rows:
        open_at = _parse_ts(row["ts_open"])
        close_at = open_at + timedelta(weeks=1)
        if close_at > as_of and close_at <= now:
            out.append(
                {
                    "open_at": open_at,
                    "close_at": close_at,
                    "high": Decimal(str(row["high"])),
                    "low": Decimal(str(row["low"])),
                    "close": Decimal(str(row["close"])),
                    "source": str(row["source"]),
                }
            )
    return out


async def run_tracker(database: Path, run_label: str) -> dict[str, Any]:
    from app.core.db import db_manager
    from app.services.trading_workspace.publication import (
        JudgmentBar,
        JudgmentTracker,
        PublicationStore,
    )

    summary_path = OUT_DIR / "published-judgment.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    judgment = summary["judgment"]
    judgment_id = str(judgment["judgment_id"])
    as_of = _parse_ts(str(judgment["as_of"]))

    bars_raw = load_closed_after(database, as_of)
    bars = [
        JudgmentBar(
            open_ms=int(bar["open_at"].timestamp() * 1000),
            open_at=bar["open_at"],
            close_at=bar["close_at"],
            high=bar["high"],
            low=bar["low"],
            close=bar["close"],
            source=bar["source"],
        )
        for bar in bars_raw
    ]

    await db_manager.connect()
    store = PublicationStore(database=db_manager)
    tracker = JudgmentTracker(store)
    await tracker.ensure_schema()

    applied = await tracker.track_judgment(judgment_id, bars)
    replay = await tracker.track_judgment(judgment_id, bars)  # 同批立即重放
    events = await tracker.events(judgment_id)
    tracking = await tracker.tracking(judgment_id)

    return {
        "run": run_label,
        "judgment_id": judgment_id,
        "bars_after_as_of": len(bars),
        "bar_window": [bars_raw[0]["open_at"].isoformat(), bars_raw[-1]["open_at"].isoformat()],
        "first_pass": {k: applied[k] for k in ("applied_bars", "events", "phase", "terminal_kind")},
        "immediate_replay": {k: replay[k] for k in ("applied_bars", "events", "phase")},
        "event_count": len(events),
        "events": [
            {
                "bar_open_ms": event.get("bar_open_ms"),
                "kind": event.get("kind"),
                "detail": event.get("detail_json"),
                "observed_at": event.get("observed_at"),
            }
            for event in events
        ],
        "tracking": {
            "phase": tracking.get("phase") if tracking else None,
            "status": tracking.get("status") if tracking else None,
            "bars_processed": tracking.get("bars_processed") if tracking else None,
            "cursor_bar_open_ms": tracking.get("cursor_bar_open_ms") if tracking else None,
            "terminal_kind": tracking.get("terminal_kind") if tracking else None,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=OUT_DIR / "scenario.db")
    parser.add_argument("--runtime", type=Path, default=OUT_DIR / "runtime")
    parser.add_argument("--label", default="post-chain")
    args = parser.parse_args()

    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + args.db.resolve().as_posix()
    os.environ["APP_RUNTIME_ROOT"] = str(args.runtime.resolve())
    os.environ.setdefault("WORKER_PROFILE", "none")
    os.environ.setdefault("LOCAL_BOOTSTRAP_WARMUP_ENABLED", "false")

    summary = asyncio.run(run_tracker(args.db.resolve(), args.label))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "tracking-summary.json"
    if path.exists() and args.label != "post-chain":
        merged = json.loads(path.read_text(encoding="utf-8"))
        merged.setdefault("runs", []).append(summary)
        payload = merged
    else:
        payload = {"runs": [summary]}
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    printable = {k: v for k, v in summary.items() if k != "events"}
    print(json.dumps(printable, ensure_ascii=False, indent=2, default=str))
    for event in summary["events"]:
        detail = str(event["detail"])[:140]
        print(f"  event kind={event['kind']} bar={event['bar_open_ms']} detail={detail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
