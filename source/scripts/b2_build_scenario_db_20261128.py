"""B2/PD1b 深化一②：构建认证历史场景隔离库。

从生产库（只读）复制，范围按 §十二.4"回放测试按时间/标的裁剪"执行：
- ``instruments`` 全量（13 行，工作区身份校验需要）；
- ``market_candles`` 仅 btc-usdt-perp / 1w（认证样本与追踪回放的唯一价格证据，367 行）。

tw_* 表由 publication.ensure_schema() 在运行时创建，这里不预建、不预置判断/计划行。
输出 reports/b2-pd1b-20261128/scenario.db。
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

INSTRUMENT = "btc-usdt-perp"
INTERVAL = "1w"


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
    ddl = source.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if ddl is None or ddl[0] is None:
        return 0
    destination.execute(ddl[0])
    columns = _columns(source, table)
    select = f"SELECT {', '.join(_quoted(c) for c in columns)} FROM {_quoted(table)}"
    if where:
        select += f" WHERE {where}"
    rows = source.execute(select, params).fetchall()
    placeholders = ", ".join("?" for _ in columns)
    insert = (
        f"INSERT INTO {_quoted(table)} ({', '.join(_quoted(c) for c in columns)}) "
        f"VALUES ({placeholders})"
    )
    destination.executemany(insert, [tuple(row) for row in rows])
    return len(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("runtime/data/trading_system.db"))
    parser.add_argument("--output", type=Path, default=Path("reports/b2-pd1b-20261128/scenario.db"))
    args = parser.parse_args()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.source = args.source.resolve()
    args.output = args.output.resolve()
    if args.output.exists():
        args.output.unlink()
    for suffix in ("-wal", "-shm"):
        side = args.output.with_name(args.output.name + suffix)
        if side.exists():
            side.unlink()

    with (
        closing(sqlite3.connect(args.source.as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(args.output)) as dst,
    ):
        counts = {
            "instruments": _copy_table(src, dst, table="instruments"),
            "market_candles_1w": _copy_table(
                src,
                dst,
                table="market_candles",
                where="instrument_id = ? AND timeframe = ?",
                params=(INSTRUMENT, INTERVAL),
            ),
        }
        dst.commit()
        dst.execute("PRAGMA journal_mode=WAL")
        dst.commit()

    print(f"created {args.output} ({args.output.stat().st_size / 1e6:.2f} MiB)")
    print(f"  {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
