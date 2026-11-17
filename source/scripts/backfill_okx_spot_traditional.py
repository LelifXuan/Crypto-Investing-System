"""回填 OKX 现货 XQQQ-USDT / XAUT-USDT 的 1d + 4h 归档 K 线（C71/P08 传统首批）。

来源：OKX 公开接口 /api/v5/market/history-candles（无需 Key），经
app.services.network.http_client_factory 自动走 direct/proxy（本机 direct
不通、proxy 通，已实测）。

写入：market_candles（source=okx:history-candles，与 assembly 登记一致；
instrument 必须已在 instruments 目录，即 xqqq-usdt/xaut-usdt，由 bootstrap
DEFAULT_OKX_SPOT_INSTRUMENTS 播种）。幂等：UNIQUE(instrument,timeframe,ts_open,source)。

同时补目录 metadata.trading_workspace.valid_from（最早 K 线开盘时间 = 覆盖起点；
C71：覆盖起点 ≠ 上市/身份生效证明，回放不得倒填 known_at）。

用法：
    python scripts/backfill_okx_spot_traditional.py --bars 500
    python scripts/backfill_okx_spot_traditional.py --symbols XAUT-USDT --timeframes 1d
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.integrations.okx_research import OKXResearchClient
from app.repositories.market_repository import MarketRepository
from app.schemas.research import ResearchSeries

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("backfill_okx_spot")

SOURCE_KEY = "okx:history-candles"
SYMBOLS = ("XQQQ-USDT", "XAUT-USDT")
TIMEFRAME_BARS = {"1d": "1Dutc", "4h": "4H"}


def _series(symbol: str, timeframe: str) -> ResearchSeries:
    asset = symbol.split("-")[0]
    return ResearchSeries(provider="okx", asset=asset, product="SPOT", timeframe=timeframe)  # type: ignore[arg-type]


async def _weekly_history(symbol: str, bars: int):
    """OKX 周线（bar=1W）裸抓：ResearchSeries 无 1w 时间框，走原始分页。"""
    from app.schemas.research import ResearchCandle

    client = OKXResearchClient()
    rows: dict[int, ResearchCandle] = {}
    after: int | None = None
    for _page in range((bars + 99) // 100 + 2):
        params = {"instId": symbol, "bar": "1W", "limit": "100"}
        if after is not None:
            params["after"] = str(after)
        from app.integrations.okx_research import HISTORY_PATH

        payload = await client._get(HISTORY_PATH, params)
        data = payload.get("data") or []
        if not data:
            break
        for raw in data:
            candle = ResearchCandle(
                ts_open=int(raw[0]),
                open=raw[1],
                high=raw[2],
                low=raw[3],
                close=raw[4],
                volume=raw[5],
                quote_volume=raw[7],
                closed=raw[8] == "1",
            )
            rows[candle.ts_open] = candle
        after = min(rows) if rows else None
        if len(data) < 100:
            break
    ordered = [rows[k] for k in sorted(rows)][:bars]
    # 周线归档行不走 ResearchSeries（schema 无 1w 时间框）：返回裸 candle 列表，
    # main 写 market_candles(timeframe=1w) 行；周线消费走 series_publication 聚合/直读。
    from types import SimpleNamespace

    return SimpleNamespace(candles=ordered, formula_version="okx-history-v1")


async def backfill_symbol(symbol: str, timeframe: str, bars: int) -> dict:
    if timeframe == "1w":
        # 周线归档行：OKX 1W 原生周 K（Monday 00:00 UTC），不经日线聚合。
        history = await _weekly_history(symbol, bars)
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "candles": len(history.candles),
            "history": history,
        }
    series = _series(symbol, timeframe)
    # OKX instId 即 XQQQ-USDT（现货），series.instrument 拼出 XQQQ-USDT（SPOT 无后缀）。
    assert series.instrument == symbol, f"{series.instrument} != {symbol}"
    client = OKXResearchClient()
    history = await client.history(series, max_bars=bars)
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "candles": len(history.candles),
        "history": history,
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bars", type=int, default=500)
    parser.add_argument("--symbols", default=",".join(SYMBOLS))
    parser.add_argument("--timeframes", default="1d,4h")
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    timeframes = [t.strip() for t in args.timeframes.split(",") if t.strip()]
    if args.database_url:
        import os

        os.environ["DATABASE_URL"] = args.database_url

    await db_manager.connect()
    try:
        for symbol in symbols:
            instrument_id = symbol.lower()
            for timeframe in timeframes:
                result = await backfill_symbol(symbol, timeframe, args.bars)
                history = result["history"]
                logger.info(
                    "%s %s: %d bars, formula=%s",
                    symbol,
                    timeframe,
                    len(history.candles),
                    history.formula_version,
                )
                if args.dry_run:
                    continue
                async with db_manager.writer_session() as session:
                    repo = MarketRepository(session)
                    rows = [
                        MarketCandle(
                            instrument_id=instrument_id,
                            timeframe=timeframe,
                            ts_open=datetime.fromtimestamp(c.ts_open / 1000, tz=UTC),
                            open=c.open,
                            high=c.high,
                            low=c.low,
                            close=c.close,
                            volume=c.volume,
                            source=SOURCE_KEY,
                            created_at=datetime.now(UTC),
                        )
                        for c in history.candles
                    ]
                    await repo.upsert_candles(rows)
                    # 补目录 valid_from = 最早 K 线（覆盖起点；非上市证明）。
                    inst = await session.get(Instrument, instrument_id)
                    if inst is not None:
                        meta = dict(inst.metadata_json or {})
                        tw = dict(meta.get("trading_workspace") or {})
                        earliest = min(c.ts_open for c in history.candles)
                        earliest_iso = datetime.fromtimestamp(earliest / 1000, tz=UTC).isoformat()
                        if not tw.get("valid_from"):
                            tw["valid_from"] = earliest_iso
                            meta["trading_workspace"] = tw
                            inst.metadata_json = meta
                            logger.info("%s valid_from=%s", instrument_id, earliest_iso)
                logger.info("%s %s: wrote %d rows", symbol, timeframe, len(history.candles))
    finally:
        await db_manager.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
