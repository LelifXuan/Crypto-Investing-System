"""B2/PD1b 深化一①：认证周线合格样本的输入原文（对照 Gate 周线源）。

对 B1 扫描产出的 3 个周线合格时点（scan-weekly-v5.json 的
candidates_requiring_certification），认证其决策窗内全部 K 线的原文：

1. 生产库只读取出 btc-usdt-perp 1w 全部归档行（值 + created_at/closed_confirmed_at）；
2. 复用生产 ``GateIOPublicClient.get_futures_candles`` 取 Gate 现货同区间 1w K 线
   （direct 优先、transport 失败才走代理——与应用摄取同一路径，连带验证摄取映射）；
   另以裸 httpx 各做一次 direct/proxy 探测作路由证据；
3. 逐根比对 OHLCV（Decimal 精确相等，零容差）；收盘根才严格比对（未收盘根的
   Gate 现值实时变动，单独列出）；
4. 相位核对：每根 ts_open 必须落在周一 00:00 UTC 相位（345_600_000 ms）；
5. 时钟语义登记：归档 ``closed_confirmed_at`` 是**批量刷新戳**（非逐根收盘时钟），
   逐根到达时钟 = ``created_at``（批次粒度）；收盘判定由装配层按 ts_open+时长推导。

出口：决策窗内任何一根偏差 ≠ 0 或 Gate 缺根 → 认证失败（exit 1），样本按 ROADMAP
v3.1 深化一降级。全绿 → 输出认证清单供全链使用。

只读生产库；输出 reports/b2-pd1b-20261128/certification.json。
"""

from __future__ import annotations

import argparse
import asyncio
import json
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
WEEK_MS = 604_800_000
WEEK_PHASE_MS = 345_600_000
SCAN = ROOT / "reports/b1-pd1a-20261128/scan-weekly-v5.json"
OUT_DIR = ROOT / "reports/b2-pd1b-20261128"

WEEK_SECONDS = 604_800


def _parse_ts(text: str) -> datetime:
    stamp = datetime.fromisoformat(str(text).replace(" ", "T").replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def load_archive(database: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT ts_open, open, high, low, close, volume, source, created_at,"
            " closed_confirmed_at FROM market_candles"
            " WHERE instrument_id = ? AND timeframe = ? ORDER BY ts_open",
            (INSTRUMENT, INTERVAL),
        ).fetchall()
    out = []
    for row in rows:
        record = dict(row)
        record["ts_open_dt"] = _parse_ts(record["ts_open"])
        out.append(record)
    return out


def decision_window(
    archive: list[dict[str, Any]], cutoff: datetime, size: int = 240
) -> list[dict[str, Any]]:
    known = [row for row in archive if _parse_ts(row["created_at"]) <= cutoff]
    return known[-size:]


async def fetch_gate(base_url: str | None) -> list[dict[str, Any]]:
    """复用生产客户端取 Gate 1w K 线（direct 优先、transport 失败走代理）。

    端点约束：``limit`` 与 ``from``/``to`` 不能同传，而类型化的 ``get_futures_candles``
    强制带 limit → 此处直接走 ``_get``（同一 direct→proxy transport 路径）+ 生产
    ``parse_futures_candle`` 解析（摄取映射一并被验证），按 2 年窗口分块、按 ts
    去重合并。归档起点 = Gate BTC_USDT 永续上线周（2019-11-18），全范围可覆盖。
    """
    from app.integrations.gateio import GateIOPublicClient

    chunk_days = 730
    merged: dict[int, dict[str, Any]] = {}
    chunk_start = datetime(2019, 1, 1, tzinfo=UTC)
    now = datetime.now(UTC)
    async with GateIOPublicClient(base_url=base_url) as client:
        while chunk_start < now:
            chunk_end = min(chunk_start + timedelta(days=chunk_days), now)
            rows = await client._get(
                "/futures/usdt/candlesticks",
                params={
                    "contract": "BTC_USDT",
                    "interval": "1w",
                    "from": int(chunk_start.timestamp()),
                    "to": int(chunk_end.timestamp()),
                },
            )
            for row in rows or []:
                bar = client.parse_futures_candle(row)
                merged[int(bar.ts_open.timestamp())] = {
                    "ts_open": bar.ts_open,
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                }
            chunk_start = chunk_end
    return [merged[key] for key in sorted(merged)]


async def raw_probe(proxy: str | None) -> dict[str, Any]:
    """direct/proxy 各探测一次 Gate 1w 端点，只记录状态与字节数（路由证据）。"""
    import httpx

    out = {}
    for route, proxy_value in (("direct", None), ("proxy", proxy)):
        if route == "proxy" and not proxy_value:
            out[route] = {"error": "no_proxy"}
            continue
        try:
            async with httpx.AsyncClient(timeout=15, trust_env=False, proxy=proxy_value) as client:
                response = await client.get(
                    "https://api.gateio.ws/api/v4/futures/usdt/candlesticks",
                    params={"contract": "BTC_USDT", "interval": "1w", "limit": 3},
                )
            out[route] = {
                "status": response.status_code,
                "bytes": len(response.content),
            }
        except (httpx.HTTPError, OSError) as error:
            out[route] = {"error": type(error).__name__}
    return out


def compare(
    archive: list[dict[str, Any]],
    gate: list[dict[str, Any]],
    window: list[dict[str, Any]],
) -> dict[str, Any]:
    gate_by_open = {int(bar["ts_open"].timestamp()): bar for bar in gate}
    now = datetime.now(UTC)
    deviations: list[dict[str, str]] = []
    beyond_coverage_window: list[str] = []
    checked = 0
    open_bars = 0
    for row in window:
        ts_open = int(row["ts_open_dt"].timestamp())
        gate_bar = gate_by_open.get(ts_open)
        if gate_bar is None:
            beyond_coverage_window.append(row["ts_open"])
            continue
        if row["ts_open_dt"] + timedelta(weeks=1) > now:
            open_bars += 1
            continue  # 未收盘根不严格比对（Gate 现值实时变动）
        checked += 1
        for field in ("open", "high", "low", "close", "volume"):
            archived = Decimal(str(row[field]))
            source = gate_bar[field]
            if source is None or archived != source:
                deviations.append(
                    {
                        "ts_open": row["ts_open"],
                        "field": field,
                        "archived": str(archived),
                        "gate": "None" if source is None else str(source),
                    }
                )
    phases_bad = [
        row["ts_open"]
        for row in archive
        if (int(row["ts_open_dt"].timestamp()) * 1000 - WEEK_PHASE_MS) % WEEK_MS != 0
    ]
    return {
        "window_bars": len(window),
        "strictly_compared": checked,
        "open_bars_skipped": open_bars,
        "beyond_coverage_in_window": beyond_coverage_window,
        "deviations": deviations,
        "phase_violations": phases_bad,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "runtime/data/trading_system.db")
    parser.add_argument("--gate-base-url", type=str, default=None)
    args = parser.parse_args()

    scan = json.loads(SCAN.read_text(encoding="utf-8"))
    candidates = scan["candidates_requiring_certification"]
    cutoffs = [entry["cutoff"] for entry in candidates]

    archive = load_archive(args.source)
    primary_cutoff = _parse_ts(cutoffs[0])
    window = decision_window(archive, primary_cutoff)

    from app.services.network.proxy_detector import detect_proxy

    proxy_info = asyncio.run(raw_probe(detect_proxy().selected_proxy))
    gate_bars = asyncio.run(fetch_gate(args.gate_base_url))
    report = compare(archive, gate_bars, window)

    certified = (
        not report["deviations"]
        and not report["beyond_coverage_in_window"]
        and not report["phase_violations"]
    )
    out = {
        "instrument": INSTRUMENT,
        "interval": INTERVAL,
        "source_archive": str(args.source),
        "archive_source_tag": archive[0]["source"] if archive else None,
        "candidates": candidates,
        "cutoffs": cutoffs,
        "primary_cutoff": primary_cutoff.isoformat(),
        "decision_window_bars": len(window),
        "gate_bars_fetched": len(gate_bars),
        "raw_probe": proxy_info,
        "clock_semantics_note": (
            "closed_confirmed_at 为批量刷新戳（2026-11-23 两批次 ×239/×127），非逐根收盘时钟；"
            "逐根到达时钟=created_at（批次粒度）；收盘判定由装配层按 ts_open+时长推导"
        ),
        "result": report,
        "certified": certified,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "certification.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in out.items() if k != "result"}, ensure_ascii=False, indent=2))
    print(
        f"\nstrict={report['strictly_compared']} deviations={len(report['deviations'])}"
        f" beyond_coverage={len(report['beyond_coverage_in_window'])}"
        f" phase_violations={len(report['phase_violations'])}"
    )
    if report["deviations"]:
        print("deviations sample:", report["deviations"][:5])
    print("CERTIFIED" if certified else "NOT CERTIFIED")
    return 0 if certified else 1


if __name__ == "__main__":
    raise SystemExit(main())
