"""Codex 复核反例的真实库复现（2026-11-21）。

Codex 在 SQLite 内存库中复现了缺陷：先写入收盘前的 OHLCV，收盘后再以**相同值**
upsert，``verified_closed_row`` 仍返回 False。本脚本用真实 ORM + 真实仓储走同一
路径，验证三件事：

1. 盘中入库的行判为不可核验（False）；
2. 收盘后同值重读会写 ``closed_confirmed_at``（证据不再丢失）；
3. 有了确认时刻之后，该行进入可核验窗口（True），且 ``created_at`` 保持首次入库语义。

运行：``PYTHONPATH=. python scripts/verify_candle_confirmation_20261121.py``
"""

from __future__ import annotations

import asyncio
import gc
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.base import Base
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.repositories.market_repository import MarketRepository
from app.services.trading_workspace.history_assembly import verified_closed_row

OPENED = datetime(2026, 11, 10, tzinfo=UTC)
BAR_CLOSE = OPENED + timedelta(days=1)


def _candle(close: str = "100") -> MarketCandle:
    return MarketCandle(
        instrument_id="btc-usdt-perp",
        timeframe="1d",
        ts_open=OPENED,
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal(close),
        volume=Decimal("10"),
        source="gateio:futures.candlesticks",
    )


def _aware(value: datetime) -> datetime:
    """SQLite 读回的 DateTime 是 naive，按 UTC 解释（与仓储层同口径）。"""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def _fetch(session: AsyncSession) -> MarketCandle:
    return (
        await session.execute(select(MarketCandle).where(MarketCandle.ts_open == OPENED))
    ).scalar_one()


async def _run(tmp_root: Path) -> int:
    db_path = tmp_root / "confirm.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    failures: list[str] = []
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with session_factory() as session:
            session.add(
                Instrument(
                    instrument_id="btc-usdt-perp",
                    venue="GATEIO",
                    symbol="BTC_USDT",
                    asset_class="PERP",
                    base_ccy="BTC",
                    quote_ccy="USDT",
                    settle_ccy="USDT",
                    tick_size=Decimal("0.1"),
                    lot_size=Decimal("0.001"),
                    contract_multiplier=Decimal("1"),
                    margin_model="ISOLATED",
                    metadata_json={},
                )
            )
            await session.commit()

        # --- 1. 盘中首次入库 -------------------------------------------------
        async with session_factory() as session:
            await MarketRepository(session).upsert_candles([_candle()])
            row = await _fetch(session)
            # 真实路径由 server_default 写当前时刻；这里显式改成"盘中"以复现场景。
            row.created_at = OPENED + timedelta(hours=3)
            row.closed_confirmed_at = None
            await session.commit()

        async with session_factory() as session:
            row = await _fetch(session)
            ok = verified_closed_row(row, bar_interval="1d")
            print(f"[1] 盘中入库            verified={ok}  预期 False")
            if ok:
                failures.append("盘中入库的行被判为可核验")

        # --- 2. 收盘后同值重读：确认应被记录 --------------------------------
        async with session_factory() as session:
            await MarketRepository(session).upsert_candles([_candle()])
            await session.commit()

        async with session_factory() as session:
            row = await _fetch(session)
            print(
                f"[2] 同值重读            created_at={row.created_at} "
                f"closed_confirmed_at={row.closed_confirmed_at}"
            )
            # 真实"现在"（2026-11-21）已越过 2026-11-11 的收盘时刻，确认列应被写入。
            if row.closed_confirmed_at is None:
                failures.append("收盘后同值重读没有写入确认时刻")
            elif _aware(row.closed_confirmed_at) < BAR_CLOSE:
                failures.append("确认时刻早于收盘，不能作为证据")
            ok = verified_closed_row(row, bar_interval="1d")
            print(f"    确认后                verified={ok}  预期 True")
            if not ok:
                failures.append("收盘后同值确认的行仍被判为不可核验")
            if _aware(row.created_at) >= BAR_CLOSE:
                failures.append("created_at 被确认覆盖，首次入库语义丢失")
            first_confirmation = row.closed_confirmed_at

        # --- 3. 重复确认不推后既有时刻 ---------------------------------------
        async with session_factory() as session:
            await MarketRepository(session).upsert_candles([_candle()])
            await session.commit()
        async with session_factory() as session:
            row = await _fetch(session)
        print(f"[3] 重复读取            {first_confirmation} -> {row.closed_confirmed_at}")
        if row.closed_confirmed_at != first_confirmation:
            failures.append("重复读取改写了既有确认时刻")
    finally:
        await engine.dispose()

    print()
    if failures:
        for item in failures:
            print(f"FAIL: {item}")
        return 1
    print("PASS: 收盘后同值确认链路完整")
    return 0


async def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="candle-confirm-")
    try:
        return await _run(Path(tmpdir))
    finally:
        gc.collect()
        for _ in range(5):
            try:
                shutil.rmtree(tmpdir)
                break
            except PermissionError:
                await asyncio.sleep(0.4)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
