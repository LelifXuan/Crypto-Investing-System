"""盘中入库的 K 线不得被当成已收盘事实（2026-11-20 实测缺陷的回归守卫）。

## 缺陷现象

``/crypto?horizon=daily`` 把 BTC 2026-11-19 的日线读成「前根高点 63280.9 /
前根低点 62381.8 / 收盘 62638.7」。这三档价位 —— 以及据此画出的摆动结构与
关键位 —— **从未在任何收盘时刻成立过**。Gate.io 同一时间戳的最终收盘是
open 63033.6 / high 64055 / low 61364.5 / close 61958.4。

## 根因（两条读取路径口径不一致）

provider 的 K 线响应**包含形成中的那根**。盘中入库时它只有半根 OHLC；
收盘后同一 ``(instrument, timeframe, ts_open, source)`` 会被正式值覆盖。

- ``assemble_archive_history`` 用 ``created_at >= 该根收盘时刻`` 判定"可核验
  的已闭合事实"，于是这根被剔除（实测 240 根输入里 27 根不可核验、
  193 根在窗口之前，只剩 20 根连续后缀）。
- ``_freshness`` 与 ``_adapt_published_to_contract`` 只看墙钟 ``ts_open +
  duration <= now``，于是同一根被判为「已收盘且新鲜」。

结果：结构链路说「我不知道这根」，展示链路说「这就是最新收盘价」。

## 修复后的契约

``verified_closed_row`` 是这条规则的一处出处：``created_at >= 收盘时刻``；
``created_at`` 缺失时不限制（审计列缺失不是"盘中快照"的证据）。``upsert_candles``
在原位改写值时推进 ``created_at``，所以"最新字节版本"永远有真实入库时刻。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.trading_workspace.history_assembly import (
    closed_rows_for_workspace,
    verified_closed_row,
)

DAY = 86_400_000
ORIGIN = datetime(2026, 11, 1, tzinfo=UTC)


def _row(
    index: int,
    *,
    ingested_at: datetime | None,
    close: str = "100",
    high: str = "101",
    low: str = "99",
) -> SimpleNamespace:
    opened = ORIGIN + timedelta(days=index)
    return SimpleNamespace(
        instrument_id="btc-usdt-perp",
        timeframe="1d",
        ts_open=opened,
        open=Decimal("100"),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal("10"),
        source="gateio:futures.candlesticks",
        created_at=ingested_at,
    )


def test_bar_ingested_before_close_is_not_a_closed_fact():
    """盘中入库的半根永远不是收盘事实，即使墙钟早已越过收盘。"""
    opened = ORIGIN
    row = _row(0, ingested_at=opened + timedelta(hours=3))
    now = opened + timedelta(days=2)
    assert verified_closed_row(row, bar_interval="1d") is False
    assert closed_rows_for_workspace([row], bar_interval="1d", now=now) == []


def test_bar_ingested_after_close_is_a_closed_fact():
    opened = ORIGIN
    row = _row(0, ingested_at=opened + timedelta(days=1, seconds=5))
    now = opened + timedelta(days=2)
    assert verified_closed_row(row, bar_interval="1d") is True
    prepared = closed_rows_for_workspace([row], bar_interval="1d", now=now)
    assert len(prepared) == 1
    assert prepared[0]["closed_at"] == opened + timedelta(days=1)


def test_missing_ingest_clock_does_not_hide_real_market_data():
    """审计列缺失不构成"盘中快照"证明：展示层不因此隐藏行情。"""
    row = _row(0, ingested_at=None)
    now = ORIGIN + timedelta(days=2)
    assert verified_closed_row(row, bar_interval="1d") is True
    assert len(closed_rows_for_workspace([row], bar_interval="1d", now=now)) == 1


def test_provisional_tail_is_dropped_not_shown_as_latest_close():
    """尾根是盘中快照时必须回退到上一根真正收盘的 K 线。"""
    verified = _row(
        0, ingested_at=ORIGIN + timedelta(days=1, minutes=1), close="63033.6", high="64970.6"
    )
    provisional = _row(
        1, ingested_at=ORIGIN + timedelta(days=1, hours=3), close="62638.7", high="63280.9"
    )
    now = ORIGIN + timedelta(days=3)
    prepared = closed_rows_for_workspace([verified, provisional], bar_interval="1d", now=now)
    assert len(prepared) == 1
    assert prepared[0]["close"] == Decimal("63033.6")
    assert prepared[0]["high"] == Decimal("64970.6")


@pytest.mark.parametrize("interval,duration", [("1d", DAY), ("4h", 14_400_000)])
def test_rule_uses_the_registered_bar_duration(interval, duration):
    """阈值必须来自登记的周期时长，不能写死一天。"""
    opened = ORIGIN
    # 两行都从同一 ts_open = opened 起算，只让入库时刻相对该根收盘前后各差 1s。
    just_before = _row(0, ingested_at=opened + timedelta(milliseconds=duration - 1000))
    just_after = _row(0, ingested_at=opened + timedelta(milliseconds=duration + 1000))
    if interval == "4h":
        just_before.timeframe = just_after.timeframe = "4h"
    assert verified_closed_row(just_before, bar_interval=interval) is False
    assert verified_closed_row(just_after, bar_interval=interval) is True


def test_upsert_advances_created_at_when_values_change():
    """原位改写值时必须推进 created_at，否则归档谎称"收盘前就有收盘价"。"""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1] / "app/repositories/market_repository.py"
    ).read_text(encoding="utf-8")
    body = source.split("async def upsert_candles(", 1)[1].split("\n    async def ", 1)[0]
    # 新行与改动行都写入显式版本时刻
    assert '"created_at": revision_at' in body
    # 冲突更新分支把 created_at 一起推进
    assert '"created_at": insert_stmt.excluded.created_at' in body
    # 同值且无需确认的行不制造新版本（2026-11-21：收盘后同值确认另有独立路径）
    assert "if not changed and not confirmed:" in body
    # 同值但收盘后的首次读取要记确认，不能连带跳过
    assert "_confirmation_due(" in body


# ---------------------------------------------------------------------------
# 收盘后同值确认（2026-11-21 Codex 独立复核 T03 提出的反例）
#
# Codex 用 SQLite 内存库复现：先写入收盘前的 OHLCV，收盘后再以**相同值** upsert，
# ``verified_closed_row`` 仍返回 False。根因是「值未变不写」——created_at 永远停在
# 盘中，而 confirmed 列此前不存在。修复后两条证据任一成立即可：
#   1. created_at >= close（收盘后首次入库）
#   2. closed_confirmed_at >= close（收盘后同值确认）
# ---------------------------------------------------------------------------


def test_identical_reupsert_after_close_marks_confirmation():
    """值完全相同的收盘后重读也必须留下可核验的确认时刻。"""
    opened = ORIGIN
    bar_close = opened + timedelta(days=1)
    row = _row(
        0,
        ingested_at=opened + timedelta(hours=3),  # 盘中：半根
        close="100",
    )
    # 收盘后来源以完全相同的值再次返回
    row.closed_confirmed_at = bar_close + timedelta(minutes=30)
    assert verified_closed_row(row, bar_interval="1d") is True
    later = bar_close + timedelta(days=1)
    prepared = closed_rows_for_workspace([row], bar_interval="1d", now=later)
    assert len(prepared) == 1, "收盘后确认过的根必须进入展示窗口"


def test_confirmation_must_itself_be_after_close():
    """收盘前的"确认"不是确认——否则盘中快照会伪装成终值。"""
    opened = ORIGIN
    row = _row(0, ingested_at=opened + timedelta(hours=3))
    row.closed_confirmed_at = opened + timedelta(hours=5)  # 仍在盘中
    assert verified_closed_row(row, bar_interval="1d") is False
    assert closed_rows_for_workspace([row], bar_interval="1d", now=opened + timedelta(days=2)) == []


def test_received_after_close_still_wins_without_confirmation():
    """收盘后首次入库的行不需要 confirmed 列（旧行为不能回退）。"""
    opened = ORIGIN
    row = _row(0, ingested_at=opened + timedelta(days=1, minutes=5))
    row.closed_confirmed_at = None
    assert verified_closed_row(row, bar_interval="1d") is True


def test_both_clocks_stale_still_rejected():
    """两列都存在但都早于收盘：仍是盘中快照，必须剔除。"""
    opened = ORIGIN
    row = _row(0, ingested_at=opened + timedelta(hours=2))
    row.closed_confirmed_at = opened + timedelta(hours=6)
    assert verified_closed_row(row, bar_interval="1d") is False


def test_naive_utc_clock_is_not_shifted_by_local_offset():
    """naive 时间按 UTC 解释——不能被本机时区挪动（UTC+8 会差 8 小时）。"""
    opened = ORIGIN
    bar_close = opened + timedelta(days=1)
    row = _row(0, ingested_at=None)
    # 收盘后 1 分钟，naive（SQLite 读回的形态）
    row.created_at = (bar_close + timedelta(minutes=1)).replace(tzinfo=None)
    assert verified_closed_row(row, bar_interval="1d") is True
    # 收盘前 1 分钟，naive
    row.created_at = (bar_close - timedelta(minutes=1)).replace(tzinfo=None)
    assert verified_closed_row(row, bar_interval="1d") is False
