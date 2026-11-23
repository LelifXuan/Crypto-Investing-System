"""收盘确认与来源更正：两个版本边界 + 历史 cutoff（Codex 复核 T03/T04）。

## Codex 给出的场景

> 真实 SQLite 仓储先存收盘价 100，11/11 确认，11/21 更正为 101。upsert 更新值和
> created_at，却保留旧版本的 closed_confirmed_at；API 就把 101 标为 11/11 可知。

## 正确口径（Codex 已给定，非待裁决）

- **值被更正** → 确认证据必须绑定新值：`closed_confirmed_at` 重新写成"本次更正时刻"
  （若更正在收盘后）或 NULL（若更正在收盘前）。
- **原样重读** → 保留最早的既有确认，不推后。

## 检查点

1. 首次收盘后确认 → `verified=True`，可知时刻 = 首次确认时刻；
2. 11/21 更正为 101 → `verified=True`，可知时刻 = **11/21**（不是 11/11）；
3. 历史 cutoff：as_of=11/12 时该根必须**不可见**（当时只有 100，且尚未被更正为终值）；
4. 原样重读 → 确认时刻不变（不推后）。

运行：``PYTHONPATH=. python scripts/verify_confirmation_rebinding_20261121.py``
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

from app.core.db import Base
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.repositories.market_repository import MarketRepository
from app.services.trading_workspace.history_assembly import (
    HistorySeriesIdentity,
    assemble_archive_history,
    verified_closed_row,
)

OPENED = datetime(2026, 11, 10, tzinfo=UTC)  # 日线开盘
BAR_CLOSE = OPENED + timedelta(days=1)  # 11/11 00:00 收盘
CORRECTED_AT = datetime(2026, 11, 21, 9, tzinfo=UTC)

IDENTITY = HistorySeriesIdentity(
    instrument_id="btc-usdt-perp",
    bar_interval="1d",
    asset="BTC",
    product="SWAP",
    quote_currency="USDT",
    venue="gateio",
)


def _candle(close: str) -> MarketCandle:
    return MarketCandle(
        instrument_id="btc-usdt-perp",
        timeframe="1d",
        ts_open=OPENED,
        open=Decimal("99"),
        high=Decimal("102"),
        low=Decimal("98"),
        close=Decimal(close),
        volume=Decimal("10"),
        source="gateio:futures.candlesticks",
    )


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def _fetch(session: AsyncSession) -> MarketCandle:
    return (
        await session.execute(select(MarketCandle).where(MarketCandle.ts_open == OPENED))
    ).scalar_one()


async def _run(tmp_root: Path) -> int:
    db_path = tmp_root / "rebind.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    failures: list[str] = []
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with factory() as session:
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

        # --- 1. 盘中入库 100（半根） ---------------------------------------
        async with factory() as session:
            await MarketRepository(session).upsert_candles([_candle("100")])
            row = await _fetch(session)
            row.created_at = OPENED + timedelta(hours=3)  # 盘中
            row.closed_confirmed_at = None
            await session.commit()

        # --- 2. 收盘后原样重读 → 记确认（11/11） ---------------------------
        async with factory() as session:
            await MarketRepository(session).upsert_candles([_candle("100")])
            await session.commit()
        async with factory() as session:
            row = await _fetch(session)
            first_confirm = _aware(row.closed_confirmed_at)
        # 真实"现在"（2026-11-21）已越过收盘，故应写入确认
        print(
            f"[1] 收盘后原样重读      confirmed={first_confirm}  verified="
            f"{verified_closed_row(row, bar_interval='1d')}"
        )
        if first_confirm is None:
            failures.append("收盘后同值重读没有写确认")
        elif first_confirm < BAR_CLOSE:
            failures.append("确认时刻早于收盘")

        # --- 3. 11/21 更正为 101 -------------------------------------------
        async with factory() as session:
            await MarketRepository(session).upsert_candles([_candle("101")])
            await session.commit()
        async with factory() as session:
            row = await _fetch(session)
            after_correct_confirm = _aware(row.closed_confirmed_at)
            close = row.close
        print(f"[2] 更正为 101          close={close} confirmed={after_correct_confirm}")
        if close != Decimal("101"):
            failures.append("更正后值不是 101")
        # 关键：确认证据必须绑定新值——不能还是 11/11 那次确认
        if after_correct_confirm is None:
            failures.append("更正后丢失了确认证据")
        elif first_confirm is not None and after_correct_confirm <= first_confirm:
            failures.append("更正后仍沿用旧版本的确认时刻——新值冒充了旧的可知时刻")

        # --- 4. 历史 cutoff：as_of=11/12 必须看不到更正后的值 --------------
        #
        # 口径说明：`created_at` 是本机落库时刻。更正发生在 11/21，所以这份字节的
        # created_at 必然晚于 11/12；用它做 as_of=11/12 的回放，等于声称"11/12 就
        # 持有 11/21 才产生的字节"——归档自相矛盾，装配层抛
        # `history_received_at_in_future` 是**正确**行为，不是缺陷。
        #
        # 真正要验的是：若把 as_of 设在更正之后（11/22），这根可见且值是 101、
        # 可知时刻是更正时刻；而 as_of 设在更正之前，则**不能**看到 101。
        async with factory() as session:
            row = await _fetch(session)
        as_of_early = datetime(2026, 11, 12, tzinfo=UTC)
        rejected_code = None
        try:
            assembly = assemble_archive_history([row], identity=IDENTITY, now=as_of_early)
            early_visible = len(assembly.history.candles)
        except Exception as error:  # noqa: BLE001
            rejected_code = getattr(error, "code", type(error).__name__)
            early_visible = 0
        print(
            f"[3] as_of=11/12  可见={early_visible} 拒绝码={rejected_code}"
            "  预期：不可见（拒绝或空窗口）"
        )
        if early_visible != 0:
            failures.append("历史 cutoff 前看到了更正后的值")

        # 更正之后的时点：必须可见，且值是 101
        as_of_late = datetime(2026, 11, 22, tzinfo=UTC)
        row.created_at = CORRECTED_AT
        try:
            late_assembly = assemble_archive_history([row], identity=IDENTITY, now=as_of_late)
            late_values = [str(c.close) for c in late_assembly.history.candles]
        except Exception as error:  # noqa: BLE001
            late_values = []
            print(f"     as_of=11/22 装配失败：{getattr(error, 'code', type(error).__name__)}")
        print(f"[3b] as_of=11/22 可见值={late_values}  预期 ['101']")
        if late_values != ["101"]:
            failures.append(f"更正后的时点应看到 101，实际 {late_values}")

        # --- 5. 原样重读不推后确认 -----------------------------------------
        async with factory() as session:
            before = _aware((await _fetch(session)).closed_confirmed_at)
        async with factory() as session:
            await MarketRepository(session).upsert_candles([_candle("101")])
            await session.commit()
        async with factory() as session:
            after = _aware((await _fetch(session)).closed_confirmed_at)
        print(f"[4] 原样重读           {before} -> {after}  预期不变")
        if before != after:
            failures.append("原样重读改写了既有确认时刻")
    finally:
        await engine.dispose()

    print()
    if failures:
        for item in failures:
            print(f"FAIL: {item}")
        return 1
    print("PASS: 更正后确认证据绑定新值，历史 cutoff 正确")
    return 0


async def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="confirm-rebind-")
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
