"""记录一次归档/发布状态观测（只读，2026-11-25 ZCODE 批）。"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

DB = Path("reports/zcode-cross-close-20261125/runtime/data/trading_system.db")
OUT = Path("reports/zcode-cross-close-20261125/observations.jsonl")


def main() -> int:
    label = sys.argv[1] if len(sys.argv) > 1 else "unlabeled"
    row: dict = {"at": datetime.now(timezone.utc).isoformat(), "label": label}
    with sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        for timeframe in ("1d", "4h", "1w"):
            record = connection.execute(
                "SELECT ts_open, close, created_at, closed_confirmed_at FROM market_candles "
                "WHERE instrument_id = 'btc-usdt-perp' AND timeframe = ? "
                "ORDER BY ts_open DESC LIMIT 1",
                (timeframe,),
            ).fetchone()
            count = connection.execute(
                "SELECT COUNT(*) FROM market_candles "
                "WHERE instrument_id = 'btc-usdt-perp' AND timeframe = ?",
                (timeframe,),
            ).fetchone()[0]
            row[timeframe] = (
                {
                    "rows": count,
                    "latest_open": str(record["ts_open"]),
                    "close": record["close"],
                    "created_at": str(record["created_at"]),
                    "closed_confirmed_at": (
                        str(record["closed_confirmed_at"])
                        if record["closed_confirmed_at"] is not None
                        else None
                    ),
                }
                if record
                else None
            )
        heads = {}
        for record in connection.execute(
            "SELECT view_key, seq, input_sequence, published_at FROM tw_publish_head"
        ):
            heads[record["view_key"]] = {
                "seq": record["seq"],
                "input_seq": record["input_sequence"],
                "published_at": record["published_at"],
            }
        row["publish_heads"] = heads
        row["judgments"] = connection.execute("SELECT COUNT(*) FROM tw_judgment").fetchone()[0]
        row["judgment_events"] = connection.execute(
            "SELECT COUNT(*) FROM tw_judgment_event"
        ).fetchone()[0]
    with OUT.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(row, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
