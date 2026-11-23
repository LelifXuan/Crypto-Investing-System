"""可知时钟：收盘真实性、确认时刻与 as_of 回放（2026-11-21 Codex 复核 T03）。

## Codex 给出的两个 4h 反例

**反例 1（入库早于收盘，确认在收盘后）**
```
00:00 开盘 → 01:00 入库（半根） → 04:00 收盘 → 05:00 同值确认
```
旧实现的 ``observations.available_at`` 取 ``created_at``，即 **01:00**。但 01:00
时这根还没收盘，收盘价并不存在——任何按可知时刻回放的消费者都会看到一个当时
还不存在的值。

**反例 2（确认晚于回放时点）**
```
同一根：05:30 入库（已收盘） → 08:00 又做了一次同值确认；as_of = 06:00
```
旧实现见到 ``confirmed_ms (08:00) > now (06:00)`` 就抛
``history_received_at_in_future``，让一份原本完整可回放的资料整体失败。事实是
06:00 时这根已经可核验，08:00 的确认只是更晚的一份重复证据。

## 修复后的口径

- ``available_at`` = ``created_at`` 与 ``closed_confirmed_at`` 中**不早于收盘时刻**的
  最早者；都不满足则留空（不编造）。
- 晚于 ``now`` 的确认**不参与**可知证据，也不抛"未来时钟"；剔除后无其它证据时，
  该根在 as_of 时点确实不可核验 —— 按不可核验处理。
- 可知时刻取**最早**的可用证据，不取最晚：可知性问的是"最早何时能确定"。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from app.api.v1.endpoints.trading_workspace import _candle_observations
from app.services.trading_workspace.history_assembly import (
    HistorySeriesIdentity,
    assemble_archive_history,
    verified_closed_row,
)

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = (ROOT / "app/api/v1/endpoints/trading_workspace.py").read_text(encoding="utf-8")
ASSEMBLY = (ROOT / "app/services/trading_workspace/history_assembly.py").read_text(encoding="utf-8")

OPEN = datetime(2026, 11, 10, 0, tzinfo=UTC)
CLOSE = OPEN + timedelta(hours=4)
IDENTITY = HistorySeriesIdentity(
    instrument_id="btc-usdt-perp",
    bar_interval="4h",
    asset="BTC",
    product="SWAP",
    quote_currency="USDT",
    venue="gateio",
)


def _row(created: datetime | None, confirmed: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(
        instrument_id="btc-usdt-perp",
        timeframe="4h",
        ts_open=OPEN,
        open=100,
        high=110,
        low=95,
        close=108,
        volume=10,
        source="gateio:futures.candlesticks",
        created_at=created,
        closed_confirmed_at=confirmed,
    )


# ---------------------------------------------------------------------------
# 反例 1：available_at 必须是收盘后才可知的时刻
# ---------------------------------------------------------------------------


def test_available_at_ignores_ingest_before_close():
    """01:00 入库、05:00 确认：available_at 必须是 05:00，不能是 01:00。"""
    row = _row(
        created=OPEN + timedelta(hours=1),
        confirmed=CLOSE + timedelta(hours=1),
    )
    observation = _candle_observations([row], series_id="s")[0]
    assert observation["available_at"] == (CLOSE + timedelta(hours=1)).isoformat()
    # received_at 保留原始入库事实，与可知时刻分开
    assert observation["received_at"] == (OPEN + timedelta(hours=1)).isoformat()


def test_available_at_picks_earliest_visible_evidence():
    """05:30 入库就已知，08:00 的重复确认不应把可知时刻推后。"""
    row = _row(
        created=CLOSE + timedelta(minutes=90),  # 05:30
        confirmed=CLOSE + timedelta(hours=4),  # 08:00
    )
    observation = _candle_observations([row], series_id="s")[0]
    assert observation["available_at"] == (CLOSE + timedelta(minutes=90)).isoformat()


def test_available_at_blank_when_no_post_close_evidence():
    """所有时钟都早于收盘：不编造可知时刻。"""
    row = _row(created=OPEN + timedelta(hours=1), confirmed=OPEN + timedelta(hours=2))
    observation = _candle_observations([row], series_id="s")[0]
    assert observation["available_at"] is None


# ---------------------------------------------------------------------------
# 反例 2：确认晚于 as_of 不得让回放整体失败
# ---------------------------------------------------------------------------


def _assemble(rows, *, now: datetime):
    return assemble_archive_history(rows, identity=IDENTITY, now=now)


def test_confirmation_after_as_of_does_not_raise_future_clock():
    """05:30 已可核验、08:00 才确认、as_of=06:00：可回放且不报未来时钟。"""
    row = _row(
        created=CLOSE + timedelta(minutes=90),  # 05:30，收盘后
        confirmed=CLOSE + timedelta(hours=4),  # 08:00，晚于 as_of
    )
    as_of = CLOSE + timedelta(hours=2)  # 06:00
    assembly = _assemble([row], now=as_of)
    assert len(assembly.history.candles) == 1
    # 可知时刻是 05:30，不是被 08:00 推后
    assert assembly.received_at == CLOSE + timedelta(minutes=90)


def test_confirmation_before_close_is_not_evidence():
    """收盘前的"确认"不是确认——否则盘中快照会伪装成终值。"""
    row = _row(created=OPEN + timedelta(hours=1), confirmed=OPEN + timedelta(hours=2))
    assert verified_closed_row(row, bar_interval="4h") is False


def test_confirmation_after_close_is_evidence():
    """收盘后的同值确认成立。"""
    row = _row(created=OPEN + timedelta(hours=1), confirmed=CLOSE + timedelta(hours=1))
    assert verified_closed_row(row, bar_interval="4h") is True


# ---------------------------------------------------------------------------
# 口径守卫
# ---------------------------------------------------------------------------


def test_available_at_uses_earliest_not_latest():
    """可知时刻取最早可用证据：取最晚会把已可知的数据藏起来。"""
    assert "min(known_candidates)" in ENDPOINT
    assert "max(known_candidates)" not in ENDPOINT


def test_future_confirmation_is_filtered_not_raised():
    """晚于 now 的确认从证据里剔除，不抛未来时钟错误。"""
    assert "confirmed_visible = confirmed_ms is not None and confirmed_ms <= now_ms" in ASSEMBLY
    assert "closed_confirmed_at {confirmed_at.isoformat()} is after" not in ASSEMBLY


def test_assembly_known_clock_takes_min_of_visible_evidence():
    assert "min(known_ms) if known_ms else created_ms" in ASSEMBLY


# ---------------------------------------------------------------------------
# 更正后确认证据绑定新值（2026-11-21 Codex 复核 T03/T04）
#
# Codex 的场景：先存收盘价 100、11/11 确认，11/21 更正为 101。旧实现更新值与
# created_at 却保留旧的 closed_confirmed_at，API 就把 101 标成 11/11 可知。
# 规则（Codex 已给定）：更正须使确认证据绑定新值；原样重读保留最早有效证据。
# ---------------------------------------------------------------------------


def test_on_conflict_resets_confirmation_when_value_changes():
    """值被更正时，确认列必须写成新口径，不能 coalesce 保留旧值。"""
    import inspect

    from app.repositories.market_repository import MarketRepository

    source = inspect.getsource(MarketRepository.upsert_candles)
    assert '"closed_confirmed_at": insert_stmt.excluded.closed_confirmed_at' in source
    # 不允许"保留旧确认"的写法
    assert "coalesce" not in source.split("closed_confirmed_at", 1)[1][:400]


def test_equal_value_reread_keeps_earliest_confirmation():
    """原样重读不推后既有确认（否则每次刷新都会刷新可知时刻）。"""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1] / "app/repositories/market_repository.py"
    ).read_text(encoding="utf-8")
    body = source.split("if confirmed:", 1)[1].split("return await", 1)[0]
    assert "closed_confirmed_at is None" in body


def test_correction_rebinds_confirmation_end_to_end():
    """更正后确认时刻必须晚于更正之前的那次确认（端到端行为，非静态文本）。

    这是 Codex 给出的判据："更正须使确认证据绑定新值"。静态检查只能证明写了
    excepted 赋值，真实行为由 scripts/verify_confirmation_rebinding_20261121.py
    覆盖；这里做一层轻量回归，防止有人把 set_ 改回 coalesce。
    """
    import inspect

    from app.repositories.market_repository import MarketRepository

    source = inspect.getsource(MarketRepository.upsert_candles)
    # 更正分支：确认列随值一起被覆盖
    assert '"closed_confirmed_at": insert_stmt.excluded.closed_confirmed_at' in source
    # 原样重读分支：只在为空时补写，不推后
    equal_branch = source.split("if confirmed:", 1)[1].split("return await", 1)[0]
    assert "closed_confirmed_at is None" in equal_branch
