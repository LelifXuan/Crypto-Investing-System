"""构建跨收盘观测的有界库（2026-11-25 ZCODE 批）。

从生产库只读复制：
- instruments 全量（品种目录）
- market_candles 仅 btc-usdt-perp × {1d,4h,1w} 各最新 320 根
- tw_* 九表全量（判断/计划/预算/发布/任务）
其余表只建结构不拷数据（indicator_runs/observations 百万级，严禁复制）。
生产库全程 mode=ro；目标已存在则拒绝覆盖。
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from sqlalchemy import create_engine

from app.core.db import Base

CANDLE_KEEP = 320
CANDLE_SCOPES = [("btc-usdt-perp", "1d"), ("btc-usdt-perp", "4h"), ("btc-usdt-perp", "1w")]
TW_TABLES = [
    "tw_judgment",
    "tw_judgment_event",
    "tw_judgment_tracking",
    "tw_plan",
    "tw_plan_budget",
    "tw_plan_ledger",
    "tw_publication",
    "tw_publish_head",
    "tw_refresh_job",
]


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _ensure_table(source: sqlite3.Connection, destination: sqlite3.Connection, table: str) -> None:
    """tw_* 等表不在 SQLAlchemy Base 内：直拷生产库 DDL。"""
    exists = destination.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if exists:
        return
    ddl = source.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if not ddl or not ddl[0]:
        raise RuntimeError(f"source has no DDL for table {table!r}")
    destination.execute(ddl[0])


def _columns(connection: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in connection.execute(f"PRAGMA table_info({_quoted(table)})")]


def _copy_where(
    source: sqlite3.Connection,
    destination: sqlite3.Connection,
    table: str,
    where_sql: str = "",
    order_limit: str = "",
) -> int:
    source_columns = set(_columns(source, table))
    destination_columns = _columns(destination, table)
    common = [column for column in destination_columns if column in source_columns]
    if not common:
        raise RuntimeError(f"No compatible columns for table {table!r}")
    column_sql = ", ".join(_quoted(column) for column in common)
    select_sql = f"SELECT {column_sql} FROM {_quoted(table)}"
    if where_sql:
        select_sql += f" WHERE {where_sql}"
    if order_limit:
        select_sql += f" {order_limit}"
    insert_sql = (
        f"INSERT INTO {_quoted(table)} ({column_sql}) VALUES ({', '.join('?' for _ in common)})"
    )
    copied = 0
    cursor = source.execute(select_sql)
    while batch := cursor.fetchmany(500):
        destination.executemany(insert_sql, batch)
        copied += len(batch)
    return copied


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    source_path = Path(args.source).resolve()
    output_path = Path(args.output).resolve()
    if source_path == output_path:
        raise ValueError("must not overwrite the source database")
    if not source_path.is_file():
        raise FileNotFoundError(source_path)
    if output_path.exists():
        raise FileExistsError(f"refusing to overwrite {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(f"sqlite:///{output_path.as_posix()}")
    Base.metadata.create_all(engine)
    engine.dispose()

    summary: dict[str, int] = {}
    source = sqlite3.connect(f"file:{source_path.as_posix()}?mode=ro", uri=True)
    destination = sqlite3.connect(output_path.as_posix())
    try:
        for table in ["instruments", "market_candles", *TW_TABLES]:
            _ensure_table(source, destination, table)
        summary["instruments"] = _copy_where(source, destination, "instruments")
        candles = 0
        for instrument_id, timeframe in CANDLE_SCOPES:
            candles += _copy_where(
                source,
                destination,
                "market_candles",
                f"instrument_id = '{instrument_id}' AND timeframe = '{timeframe}'",
                "ORDER BY ts_open DESC LIMIT 320",
            )
        summary["market_candles"] = candles
        for table in TW_TABLES:
            summary[table] = _copy_where(source, destination, table)
        destination.commit()
    finally:
        source.close()
        destination.close()
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
