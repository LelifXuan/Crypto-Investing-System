"""B3 主线卡：R4 前置四格验证——XQQQ/XAUT 日/周的"来源→装配"两列。

四格 = {xqqq-usdt, xaut-usdt} × {daily, weekly}。每格两步（全部生产代码路径）：

1. **源认证**：复用 ``fetch_okx_spot_candles``（与摄取同一映射/分页/闭合过滤）取
   OKX 现货原文，与归档已闭合根逐字段 Decimal 比对（零容差）；超出 OKX
   history-candles 保留期的归档根单列，不计偏差；
2. **装配**：按最近到达批次 cutoff 做 PIT 装配（assemble + build_workspace，
   traditional_daily/traditional_weekly profile），登记结构能力、机会数、阻断原因
   与**短历史诚实表达**（xqqq 周线仅 19 根：结构引擎给什么就是什么，不造数）。

发布→屏幕列由隔离实例阶段另行执行（b3_four_grid_screen_20261128.py）。
只读生产库。输出 reports/b3-four-grid-20261128/four-grid.json。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT_DIR = ROOT / "reports/b3-four-grid-20261128"
PROD_DB = ROOT / "runtime/data/trading_system.db"
GRIDS = [
    ("xqqq-usdt", "weekly", "1w", "traditional_weekly"),
    ("xqqq-usdt", "daily", "1d", "traditional_daily"),
    ("xaut-usdt", "weekly", "1w", "traditional_weekly"),
    ("xaut-usdt", "daily", "1d", "traditional_daily"),
]
BAR_MS = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000, "1w": 604_800_000}


def _ingest_imports():
    from app.services.okx_market_candles import fetch_okx_spot_candles, okx_spot_reference

    return fetch_okx_spot_candles, okx_spot_reference


def _parse_ts(text: str) -> datetime:
    stamp = datetime.fromisoformat(str(text).replace(" ", "T").replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def load_archive(instrument_id: str, interval: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(PROD_DB.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT ts_open, open, high, low, close, volume, source, created_at"
            " FROM market_candles WHERE instrument_id = ? AND timeframe = ?"
            " ORDER BY ts_open",
            (instrument_id, interval),
        ).fetchall()
    out = []
    for row in rows:
        record = dict(row)
        record["ts_open"] = _parse_ts(record["ts_open"])
        record["ts_open_dt"] = record["ts_open"]
        for key in ("created_at", "closed_confirmed_at"):
            if record.get(key) is not None:
                record[key] = _parse_ts(record[key])
        out.append(record)
    return out


async def certify_source(
    instrument: Any, interval: str, archive: list[dict[str, Any]]
) -> dict[str, Any]:
    window = archive[-240:]
    source_by_open = await _fetch_contract_bars(instrument, interval, window)
    now_ms = int(datetime.now(UTC).timestamp() * 1000)

    deviations: list[dict[str, str]] = []
    beyond_retention = 0
    compared = 0
    for row in window:
        open_ms = int(row["ts_open_dt"].timestamp() * 1000)
        if open_ms + BAR_MS[interval] > now_ms:
            continue  # 未闭合根不比对
        bar = source_by_open.get(open_ms)
        if bar is None:
            beyond_retention += 1
            continue
        compared += 1
        for field in ("open", "high", "low", "close", "volume"):
            archived = Decimal(str(row[field]))
            source_value = bar.get(field)
            if source_value is None or archived != Decimal(str(source_value)):
                deviations.append(
                    {
                        "ts_open": row["ts_open"],
                        "field": field,
                        "archived": str(archived),
                        "okx": str(source_value),
                    }
                )
    return {
        "window_bars": len(window),
        "strictly_compared": compared,
        "beyond_okx_retention": beyond_retention,
        "deviations": deviations,
    }


async def _fetch_contract_bars(
    instrument: Any, interval: str, window: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    """按**归档行的合同 bar 身份**取 OKX 原文。

    周线归档 = OKX 原生 ``1W``（UTC+8 周界，B1 相位表已登记 316.8M）→ 走
    ``fetch_okx_spot_candles``。日线归档 = 工作区合同身份 ``1Dutc``（00:00 UTC，
    ResearchSeries.okx_bar）→ 走 OKXResearchClient 同路径分页，映射与
    ``fetch_okx_spot_candles`` 相同（ts/o/h/l/c/v + confirm 过滤）。
    """
    if interval != "1d":
        fetch_okx_spot_candles, _ = _ingest_imports()
        fetch_limit = min(max(len(window) + 40, 100), 1200)
        bars = await fetch_okx_spot_candles(instrument, interval, fetch_limit)
        return {
            int(bar.ts_open.timestamp() * 1000): {
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
            }
            for bar in bars
        }

    from app.integrations.okx_research import HISTORY_PATH, OKXResearchClient

    reference = _ingest_imports()[1]
    _, symbol, _ = reference(instrument)
    client = OKXResearchClient()
    merged: dict[int, dict[str, Decimal]] = {}
    after: int | None = None
    for _ in range(6):
        params: dict[str, str] = {"instId": symbol, "bar": "1Dutc", "limit": "300"}
        if after is not None:
            params["after"] = str(after)
        payload = await client._get(HISTORY_PATH, params)
        data = payload.get("data") or []
        if not data:
            break
        oldest = None
        for raw in data:
            if not isinstance(raw, list) or len(raw) != 9 or raw[8] not in {"0", "1"}:
                continue
            ts_ms = int(raw[0])
            oldest = ts_ms if oldest is None else min(oldest, ts_ms)
            if raw[8] != "1":
                continue
            merged[ts_ms] = {
                "open": Decimal(str(raw[1])),
                "high": Decimal(str(raw[2])),
                "low": Decimal(str(raw[3])),
                "close": Decimal(str(raw[4])),
                "volume": Decimal(str(raw[5])),
            }
        if oldest is None or len(merged) >= len(window) + 40:
            break
        after = oldest
    return merged


async def assemble_cell(
    instrument: Any, interval: str, profile_id: str, archive: list[dict[str, Any]]
) -> dict[str, Any]:
    from app.api.v1.endpoints.trading_workspace import _history_identity
    from app.services.trading_workspace.history_assembly import (
        HistoryAssemblyError,
        assemble_archive_history,
        build_workspace_from_history,
    )
    from app.services.trading_workspace.profiles import get_profile

    latest_batch = max(row["created_at"] for row in archive)
    cutoff = _parse_ts(str(latest_batch))
    window = [row for row in archive if _parse_ts(str(row["created_at"])) <= cutoff][-240:]
    profile = get_profile(profile_id)
    identity = _history_identity(instrument, interval)
    try:
        assembly = assemble_archive_history(window, identity=identity, now=cutoff)
        outcome = build_workspace_from_history(
            assembly.history,
            instrument=instrument,
            profile=profile,
            source_refs=[f"{instrument.instrument_id}:{interval}"],
            assembly=assembly,
        )
    except HistoryAssemblyError as exc:
        return {
            "assembly": "rejected",
            "code": exc.code,
            "note": "装配拒绝按原样登记（短历史/能力边界诚实表达，不造数）",
        }
    workspace = outcome.workspace
    opportunities = []
    for item in workspace.opportunities:
        state = getattr(item.state, "value", str(item.state))
        trigger = dict(item.trigger or {})
        opportunities.append(
            {
                "opportunity_id": str(item.opportunity_id),
                "direction": str(item.direction),
                "setup": str(item.setup),
                "state": state,
                "blocked_reasons": [str(reason) for reason in (item.blocked_reasons or [])],
                "entry_low": str(trigger.get("entry_zone_low") or ""),
                "target": str(trigger.get("target") or ""),
            }
        )
    bridge = outcome.bridge
    history = assembly.history
    structure_sources = getattr(bridge, "sources", None)
    series_timeframe = getattr(getattr(history, "series", None), "timeframe", None)
    return {
        "assembly": "ok",
        "cutoff": cutoff.isoformat(),
        "window_bars": len(window),
        "series": series_timeframe,
        "structure_trend": str(outcome.bridge.trend.value),
        "structure_sources": structure_sources,
        "opportunities": opportunities,
        "opportunity_count": len(opportunities),
    }


async def main_async() -> dict[str, Any]:
    from sqlalchemy import create_engine
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.orm import Session

    from app.db.models.instrument import Instrument
    from app.repositories.market_repository import MarketRepository
    from app.services.market import MarketService
    from app.services.trading_workspace.profiles import map_catalog_instrument

    engine = create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(PROD_DB.as_uri() + "?mode=ro", uri=True),
    )
    # 摄取侧 instrument 走生产 MarketService（带 metadata_json 的模型），与
    # fetch_okx_spot_candles 的真实调用路径一致。
    ro_uri = "sqlite+aiosqlite:///" + PROD_DB.resolve().as_posix() + "?mode=ro"
    async_engine = create_async_engine(ro_uri)
    session_factory = async_sessionmaker(async_engine, expire_on_commit=False)
    results: dict[str, Any] = {"grids": [], "generated_at": datetime.now(UTC).isoformat()}
    try:
        async with session_factory() as async_session:
            market = MarketService(MarketRepository(async_session))
            market_instruments = {
                instrument_id: await market._require_instrument(instrument_id)
                for instrument_id in sorted({grid[0] for grid in GRIDS})
            }
        with Session(engine) as session:
            for instrument_id, horizon, interval, profile_id in GRIDS:
                mapped = map_catalog_instrument(session.get(Instrument, instrument_id))
                instrument = mapped.instrument
                assert instrument is not None, f"{instrument_id} missing"
                archive = load_archive(instrument_id, interval)
                source = await certify_source(market_instruments[instrument_id], interval, archive)
                assembly = await assemble_cell(instrument, interval, profile_id, archive)
                cell = {
                    "instrument": instrument_id,
                    "horizon": horizon,
                    "interval": interval,
                    "profile": profile_id,
                    "archive_rows": len(archive),
                    "archive_source": archive[0]["source"] if archive else None,
                    "source_certification": source,
                    "assembly": assembly,
                    "cell_green": (
                        not source["deviations"]
                        and source["beyond_okx_retention"] == 0
                        and assembly.get("assembly") == "ok"
                    ),
                }
                results["grids"].append(cell)
                print(
                    f"[{instrument_id} {horizon}] compared={source['strictly_compared']}"
                    f" deviations={len(source['deviations'])}"
                    f" beyond_retention={source['beyond_okx_retention']}"
                    f" assembly={assembly.get('assembly')}"
                    f" opps={assembly.get('opportunity_count', 'rejected')}"
                    f" green={cell['cell_green']}"
                )
    finally:
        engine.dispose()
        await async_engine.dispose()
    return results


def main() -> int:
    results = asyncio.run(main_async())
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "four-grid.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    green = sum(1 for cell in results["grids"] if cell["cell_green"])
    print(f"\nfour-grid: {green}/4 cells source+assembly green")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
