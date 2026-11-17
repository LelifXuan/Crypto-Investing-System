"""为 instruments 目录补齐 trading_workspace 身份元数据（P05.2 真实可用性补齐）。

背景（2026-11-17，P0#2 报告阻断项）：`/api/v1/trading-workspace/opportunities`
与 `/context` 在真实实例返回 409 `instrument_identity_incomplete`，因为
`map_catalog_instrument` 无法从 `instruments.metadata` 取到 `calendar_id` 与
`valid_from`。

本脚本把**可从既有字段确定性推导**的身份写进 `metadata.trading_workspace`：

- `calendar_id`：CRYPTO 永续/现货 → `crypto-24x7`（24×7 无休市，已核验的日历）
- `valid_from`：取该标的**最早已归档 K 线的开盘时刻**（不是 created_at 记录写入
  时间——后者不是身份生效时刻，见 profiles.map_catalog_instrument 的注释）
- `product`：`PERP` → `linear_perp`；`SPOT` → `spot`
- `market`：`CRYPTO`（当前目录仅 crypto 标的）

**不推导**：`multiplier`（合约乘数需与交易所元数据核对，Gate 的 quanto_multiplier
尚未登记——保持现状由 map_catalog_instrument 判缺）、`shortable`（需真实借券证据）。

用法：
    python scripts/backfill_instrument_trading_workspace_metadata.py --dry-run
    python scripts/backfill_instrument_trading_workspace_metadata.py --apply

设计：只改 `metadata` 这一个 JSON 列，逐行记录 before/after 到报告；`--apply`
需要显式指定且默认 dry-run。不删改任何其他列，可回滚（报告里保留原 metadata）。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DB = REPO / "source" / "runtime" / "data" / "trading_system.db"
REPORT_DIR = REPO / "reports" / "instrument-identity-backfill"

PRODUCT_BY_ASSET_CLASS = {
    "PERP": "linear_perp",
    "SWAP": "linear_perp",
    "SPOT": "spot",
}


def _market_for(venue: str, asset_class: str) -> str | None:
    """当前只支持 crypto 目录；股票/商品目录未建立，明确返回 None 而不是猜。"""
    venue_upper = (venue or "").upper()
    if venue_upper in {"GATEIO", "OKX", "BINANCE", "BYBIT"}:
        return "crypto"
    return None


def _calendar_for(market: str) -> str | None:
    if market == "crypto":
        return "crypto-24x7"
    return None  # traditional 需交易所日历（P08.1 已实现 NYSE 但目录未建立）


def _earliest_candle_open(con: sqlite3.Connection, instrument_id: str) -> str | None:
    row = con.execute(
        "select min(ts_open) from market_candles where instrument_id = ?",
        (instrument_id,),
    ).fetchone()
    return row[0] if row and row[0] else None


def _normalise_ts(value: str) -> str | None:
    """统一成 UTC ISO8601；SQLite 里多为 'YYYY-MM-DD HH:MM:SS' 无时区。"""
    if not value:
        return None
    text = str(value).strip().replace(" ", "T")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def build_patch(row: dict) -> tuple[dict | None, list[str]]:
    """返回 (patch 或 None, 跳过原因列表)。只推导有确定依据的字段。"""
    reasons: list[str] = []
    market = _market_for(row["venue"], row["asset_class"])
    if market is None:
        return None, [f"market_unsupported:{row['venue']}"]
    calendar_id = _calendar_for(market)
    if calendar_id is None:
        return None, [f"calendar_unsupported:{market}"]
    product = PRODUCT_BY_ASSET_CLASS.get((row["asset_class"] or "").upper())
    if product is None:
        return None, [f"product_unsupported:{row['asset_class']}"]
    return (
        {
            "market": market,
            "product": product,
            "calendar_id": calendar_id,
            # valid_from 由调用方补（需要查行情），此处只放其余字段
        },
        reasons,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument(
        "--apply", action="store_true", help="实际写入（默认 dry-run，只打印将改内容）"
    )
    args = parser.parse_args(argv)
    if not args.db.exists():
        print(f"database not found: {args.db}", file=sys.stderr)
        return 2

    con = sqlite3.connect(str(args.db))
    con.row_factory = sqlite3.Row
    rows = con.execute("select * from instruments order by instrument_id").fetchall()
    report: list[dict] = []
    skipped: list[dict] = []

    try:
        for raw in rows:
            row = dict(raw)
            existing = {}
            try:
                existing = json.loads(row.get("metadata") or "{}")
            except json.JSONDecodeError:
                skipped.append(
                    {"instrument_id": row["instrument_id"], "reasons": ["metadata_not_json"]}
                )
                continue
            if isinstance(existing.get("trading_workspace"), dict):
                skipped.append(
                    {
                        "instrument_id": row["instrument_id"],
                        "reasons": ["already_present"],
                    }
                )
                continue
            patch, reasons = build_patch(row)
            if patch is None:
                skipped.append({"instrument_id": row["instrument_id"], "reasons": reasons})
                continue
            earliest = _earliest_candle_open(con, row["instrument_id"])
            valid_from = _normalise_ts(earliest) if earliest else None
            if valid_from is None:
                skipped.append(
                    {
                        "instrument_id": row["instrument_id"],
                        "reasons": ["no_archived_candles_for_valid_from"],
                    }
                )
                continue
            patch["valid_from"] = valid_from
            patch["backfilled_at"] = datetime.now(timezone.utc).isoformat()
            patch["backfill_source"] = "scripts/backfill_instrument_trading_workspace_metadata.py"
            merged = {**existing, "trading_workspace": patch}
            report.append(
                {
                    "instrument_id": row["instrument_id"],
                    "before_metadata": existing,
                    "after_metadata": merged,
                    "derived": patch,
                    "valid_from_from_candle": earliest,
                }
            )

        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        report_path = REPORT_DIR / f"backfill-{stamp}-{'apply' if args.apply else 'dryrun'}.json"
        report_path.write_text(
            json.dumps(
                {
                    "db": str(args.db),
                    "mode": "apply" if args.apply else "dry_run",
                    "candidates": len(report),
                    "skipped": len(skipped),
                    "updates": report,
                    "skipped_detail": skipped,
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf8",
        )

        if args.apply and report:
            with con:
                for item in report:
                    con.execute(
                        "update instruments set metadata = ? where instrument_id = ?",
                        (
                            json.dumps(item["after_metadata"], ensure_ascii=False),
                            item["instrument_id"],
                        ),
                    )
            print(f"applied {len(report)} row(s)")
        else:
            print(f"dry-run: {len(report)} row(s) would be updated")

        print(f"skipped: {len(skipped)}")
        for item in skipped[:10]:
            print(f"  - {item['instrument_id']}: {item['reasons']}")
        print(f"report: {report_path}")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
