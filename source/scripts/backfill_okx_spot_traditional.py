"""回填注册的 OKX 现货标的已收盘 K 线，默认覆盖交易所返回的全部历史。

1d 同时回填 OKX 原生日线与工作区 UTC 日线，两种相位保留独立的开盘时间。
1w 使用 OKX 原生周线，30d 使用 UTC 自然月。目录中的身份时间由目录维护。

用法：
    python scripts/backfill_okx_spot_traditional.py --symbols XQQQ-USDT
    python scripts/backfill_okx_spot_traditional.py --timeframes 1h,4h --bars 500 --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

logger = logging.getLogger("backfill_okx_spot")

SYMBOLS = ("XQQQ-USDT", "XAUT-USDT")
TIMEFRAMES = ("1h", "4h", "1d", "1w", "30d")
FETCH_BATCH = 1200
# 11 SQL bind parameters per insert row. Stay below SQLite's legacy 999-variable ceiling.
WRITE_BATCH = 80


async def _archive_batch(database, instrument, rows):
    from app.db.models.instrument import Instrument
    from app.repositories.market_repository import MarketRepository, candle_is_verified_close
    from app.services.closed_candles import utc
    from app.services.okx_market_candles import okx_spot_reference

    stored = 0
    async with database.writer_session() as session:
        current = await session.get(Instrument, instrument.instrument_id)
        if current is None or okx_spot_reference(current) != okx_spot_reference(instrument):
            raise ValueError("instrument_mapping_changed")
        repository = MarketRepository(session)
        now = datetime.now(UTC)
        for start in range(0, len(rows), WRITE_BATCH):
            chunk = rows[start : start + WRITE_BATCH]
            keys = [(r.instrument_id, r.timeframe, r.ts_open, r.source) for r in chunk]
            protected = set()
            for old in await repository._fetch_candles_by_keys(keys):
                if candle_is_verified_close(
                    timeframe=old.timeframe,
                    ts_open=old.ts_open,
                    created_at=old.created_at,
                    closed_confirmed_at=old.closed_confirmed_at,
                    source=old.source,
                    now=now,
                ):
                    protected.add(utc(old.ts_open))
            writable = [row for row in chunk if row.ts_open not in protected]
            await repository.upsert_candles(writable)
            stored += len(writable)
    return stored


async def backfill_symbol(database, instrument, timeframe, *, bars, utc_daily, dry_run):
    from app.services.okx_market_candles import fetch_okx_spot_candles

    fetched = stored = 0
    before = None
    while bars is None or fetched < bars:
        count = min(FETCH_BATCH, bars - fetched) if bars is not None else FETCH_BATCH
        rows = await fetch_okx_spot_candles(
            instrument, timeframe, count, utc_daily=utc_daily, to_ts=before
        )
        if rows:
            oldest = int(rows[0].ts_open.timestamp())
            if before is not None and oldest > before:
                raise ValueError("okx_pagination_no_progress")
            if not dry_run:
                stored += await _archive_batch(database, instrument, rows)
            fetched += len(rows)
            # The adapter returns ascending opens and takes an inclusive upper bound in seconds.
            before = oldest - 1
        if len(rows) < count:
            break
    logger.info(
        "%s %s%s: fetched=%d archived=%d dry_run=%s",
        instrument.symbol,
        timeframe,
        " UTC" if utc_daily else "",
        fetched,
        stored,
        dry_run,
    )
    return fetched, stored


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bars", type=int, help="每标的、每周期和相位最多回填的根数")
    parser.add_argument("--symbols", default=",".join(SYMBOLS))
    parser.add_argument("--timeframes", default=",".join(TIMEFRAMES))
    parser.add_argument("--database-url")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    symbols = tuple(dict.fromkeys(s.strip().upper() for s in args.symbols.split(",") if s.strip()))
    timeframes = tuple(dict.fromkeys(t.strip() for t in args.timeframes.split(",") if t.strip()))
    if args.bars is not None and args.bars < 1:
        parser.error("--bars must be positive")
    if not symbols or not timeframes or set(timeframes) - set(TIMEFRAMES):
        parser.error(f"provide symbols and supported timeframes ({','.join(TIMEFRAMES)})")

    # Settings and the manager are initialized by the first app import in this CLI process.
    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    from app.core.db import db_manager
    from app.db.models.instrument import Instrument

    await db_manager.connect()
    try:
        for symbol in symbols:
            async with db_manager.session() as session:
                instrument = await session.get(Instrument, symbol.lower())
            if instrument is None:
                raise ValueError(f"instrument_not_registered: {symbol}")
            for timeframe in timeframes:
                for utc_daily in (False, True) if timeframe == "1d" else (False,):
                    await backfill_symbol(
                        db_manager,
                        instrument,
                        timeframe,
                        bars=args.bars,
                        utc_daily=utc_daily,
                        dry_run=args.dry_run,
                    )
    finally:
        await db_manager.disconnect()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
