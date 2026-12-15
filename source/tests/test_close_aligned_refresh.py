"""收盘对齐刷新（2026-11-25）：desktop_light 下每根 K 线收盘后补齐一次。

背景——为什么需要这个模块的守卫：

``desktop_light`` 关闭了全部周期性缓存刷新（``precompute_worker.py`` 里的
``automatic_legacy_refresh``），worker 只处理已入队任务。2026-11-25 实测：
04:00 UTC 的 4h 收盘过去 10 分钟，归档仍停在上一根，``closed_confirmed_at``
也没补上；而同一实例只要发起一次页面 GET，任务立刻把两根都补齐。

本模块钉住「收盘对齐」的三条不变量：

1. 收盘窗口、启动补漏和未完成的重试均按目标归档根核对；
2. **周线按周一 00:00 UTC 相位**（与 Gate 归档实际使用的相位一致），
   不是 epoch 的周四；
3. 仅在目标根落库并确认后去重，空覆盖周期不触发刷新。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.workers.precompute_worker import (
    CLOSE_ALIGNED_TIMEFRAMES,
    CLOSE_ALIGNED_WINDOW_SECONDS,
    bar_duration_seconds,
    close_aligned_due,
    last_closed_bar_open_ms,
)


def ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso).replace(tzinfo=UTC).timestamp() * 1000)


def iso(value_ms: int) -> str:
    return datetime.fromtimestamp(value_ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- 周期时长


@pytest.mark.parametrize(
    "timeframe,seconds",
    [("4h", 14_400), ("1d", 86_400), ("1w", 604_800)],
)
def test_bar_duration_matches_registered_durations(timeframe: str, seconds: int) -> None:
    """时长必须与 history_assembly 登记的一致，不能另起一份。"""
    assert bar_duration_seconds(timeframe) == seconds


def test_unknown_timeframe_is_none_not_a_guess() -> None:
    assert bar_duration_seconds("3h") is None
    assert last_closed_bar_open_ms("3h", now_ms=ms("2026-11-25T04:05:00")) is None
    assert close_aligned_due("3h", now_ms=ms("2026-11-25T04:05:00")) is False


# ---------------------------------------------------------------- 窗口边界


@pytest.mark.parametrize(
    "label,timeframe,now,expected_due,expected_open",
    [
        # 4h：04:00 收盘。窗口是收盘后 20 分钟。
        ("收盘瞬间", "4h", "2026-11-25T04:00:00", True, "2026-11-25T00:00:00"),
        ("收盘前 1 秒", "4h", "2026-11-25T03:59:59", False, "2026-11-24T20:00:00"),
        ("窗口最后一秒", "4h", "2026-11-25T04:19:59", True, "2026-11-25T00:00:00"),
        ("窗口过后", "4h", "2026-11-25T04:20:00", False, "2026-11-25T00:00:00"),
        # 日线：00:00 收盘。
        ("日线收盘后 5 分", "1d", "2026-11-25T00:05:00", True, "2026-11-24T00:00:00"),
        ("日线收盘前", "1d", "2026-11-24T23:59:00", False, "2026-11-23T00:00:00"),
        # 周线：周一 00:00 UTC 收盘（即上一周结束）。
        ("周一 00:05", "1w", "2026-11-23T00:05:00", True, "2026-11-16T00:00:00"),
        ("周二 00:05（不在窗口）", "1w", "2026-11-24T00:05:00", False, "2026-11-16T00:00:00"),
        # 11-23 那根周线要到 11-30 才收，所以周二时"最近已收盘"仍是 11-16。
        ("周日 23:59（未到周一收盘）", "1w", "2026-11-22T23:59:00", False, "2026-11-09T00:00:00"),
    ],
)
def test_close_window_boundaries(
    label: str,
    timeframe: str,
    now: str,
    expected_due: bool,
    expected_open: str,
) -> None:
    now_ms = ms(now)
    assert close_aligned_due(timeframe, now_ms=now_ms) is expected_due, label
    assert iso(last_closed_bar_open_ms(timeframe, now_ms=now_ms)) == expected_open, label


def test_weekly_phase_is_monday_not_epoch_thursday() -> None:
    """周线相位必须是周一 00:00 UTC。

    2026-11-25 实测：Gate 的 ``7d`` 接口按 epoch（周四）对齐，而归档按周一重切。
    收盘对齐刷新必须以**归档相位**为准，否则会在错误的时刻尝试刷新。
    epoch 是周四，若直接用 ``now // duration - 1`` 会得到周四相位——这里钉住不能那样做。
    """
    # 周二 00:05：按周一会话，最近收盘的周线开盘是 11-16（周一）
    got = iso(last_closed_bar_open_ms("1w", now_ms=ms("2026-11-24T00:05:00")))
    assert got == "2026-11-16T00:00:00"
    # 该值必须是周一
    assert datetime.fromisoformat(got).weekday() == 0
    # 且不是周四相位（11-19）
    assert got != "2026-11-19T00:00:00"


def test_window_is_shorter_than_the_shortest_period() -> None:
    """窗口必须远小于最短参与周期，否则会跨到下一根。"""
    shortest = min(bar_duration_seconds(tf) for tf in CLOSE_ALIGNED_TIMEFRAMES)
    assert CLOSE_ALIGNED_WINDOW_SECONDS * 2 < shortest


# ---------------------------------------------------------------- 去重契约


def test_close_aligned_timeframes_are_the_research_ones() -> None:
    """只刷研究用到的周期；短周期由页面访问驱动。"""
    assert CLOSE_ALIGNED_TIMEFRAMES == ("4h", "1d", "1w")
    for tf in ("1m", "5m", "1h"):
        assert tf not in CLOSE_ALIGNED_TIMEFRAMES


def test_worker_skip_switch_is_documented_and_default_on() -> None:
    """配置开关默认开启，且注释说明了它补的是什么缺口。"""
    from pathlib import Path

    from app.core.config import Settings

    field = Settings.model_fields["close_aligned_refresh_enabled"]
    assert field.default is True
    assert field.alias == "CLOSE_ALIGNED_REFRESH_ENABLED"

    worker = (Path(__file__).resolve().parents[1] / "app/workers/precompute_worker.py").read_text(
        encoding="utf-8"
    )
    # 不能恢复"desktop_light 全量轮询刷新"
    assert 'automatic_legacy_refresh = settings.worker_profile.lower() != "desktop_light"' in worker


def test_close_aligned_refresh_bypasses_the_task_queue() -> None:
    """收盘补齐必须直接刷新，不能入队排队。

    2026-11-25 实测：``desktop_light`` 只有单并发 worker，research_price 任务在
    OKX 不可达时连续重试（ConnectError×5，单次 15s 超时），入队的收盘补齐会被
    饿死几十分钟。那比"不刷新"更糟——看起来在跑却永远补不上。
    """
    from pathlib import Path

    worker = (Path(__file__).resolve().parents[1] / "app/workers/precompute_worker.py").read_text(
        encoding="utf-8"
    )
    start = worker.index("async def _refresh_one_close_aligned")
    block = worker[start : start + 1600]
    # 读会话取源（网络不占写锁）
    assert "db_manager.session()" in block
    assert "prepare_candle_refresh" in block
    # 独立 writer 会话写库
    assert "db_manager.writer_session()" in block
    assert "apply_candle_refresh" in block


def test_close_aligned_runs_as_its_own_task() -> None:
    """收盘补齐必须是独立协程，不能挂在主循环上。

    2026-11-25 实测：写在 ``_run_loop`` 里时，主循环"取任务 → await 执行完 →
    再检查"，一个 OKX 不可达的 research_price 任务（ConnectError 连续重试 +
    单次 15s 超时）把收盘检查挡住几十分钟——归档始终不前进，日志里只有
    arming 一行。独立 task 才不会被别的长任务吞掉节拍。
    """
    from pathlib import Path

    worker = (Path(__file__).resolve().parents[1] / "app/workers/precompute_worker.py").read_text(
        encoding="utf-8"
    )
    assert "self._close_aligned_task = asyncio.create_task(" in worker
    assert '"close-aligned-refresh"' in worker
    # stop() 必须一并取消，否则离页/关机留下孤儿 task
    assert "for extra in (self._scan_task, self._close_aligned_task):" in worker
    # 主循环里不能再有收盘检查（否则又会被长任务挡住）
    main_loop_start = worker.index("async def _run_loop")
    close_loop_at = worker.index("async def _run_close_aligned_loop")
    main_loop = worker[main_loop_start:close_loop_at]
    assert "_enqueue_close_aligned_refresh" not in main_loop


def test_archive_timestamps_are_interpreted_as_utc() -> None:
    """SQLite 读回的 naive datetime 必须按 UTC 解释。

    2026-11-25 实测 bug：直接调 ``.timestamp()`` 会按本机时区（UTC+8）解释，
    11-25 04:00 的 4h 开盘被算成 11-24 20:00，「是否已收盘」整体错判 8 小时，
    导致每次重启都重复刷新同一根。仓库里 ``history_assembly._archive_utc``
    就是为此存在，这里不能另开一条不做归一化的路径。
    """
    from datetime import datetime

    from app.workers.precompute_worker import _utc_ms

    naive = datetime(2026, 11, 25, 4, 0, 0)  # 无 tzinfo，SQLite 读回形态
    aware = datetime(2026, 11, 25, 4, 0, 0, tzinfo=UTC)
    assert _utc_ms(naive) == _utc_ms(aware) == 1795579200000
    assert _utc_ms("2026-11-25 04:00:00") == 1795579200000
    assert _utc_ms(None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("clock", ["06:45", "04:01"])
async def test_covered_sequence_recovers_missing_close_and_retries(clock, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.workers import precompute_worker as module

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    now = ms("2026-11-25T" + clock + ":00")
    monkeypatch.setattr(module.time, "time", lambda: now / 1000)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text(
                    "CREATE TABLE market_candles(instrument_id text,timeframe text,"
                    "ts_open datetime,created_at datetime,closed_confirmed_at datetime)"
                )
            )
            await session.execute(
                text(
                    "INSERT INTO market_candles VALUES "
                    "('bnb-usdt-perp','4h','2026-11-24 20:00:00','2026-11-25 00:01:00',NULL),"
                    "('btc','4h','2026-11-24 20:00:00','2026-11-25 00:01:00',NULL),"
                    "('btc','4h','2026-11-25 04:00:00','2026-11-25 04:01:00',NULL)"
                )
            )
            repo = SimpleNamespace(
                session=session,
                list_instruments=AsyncMock(
                    return_value=[
                        SimpleNamespace(instrument_id="btc", venue="GATEIO", asset_class="PERP"),
                        SimpleNamespace(instrument_id="bnb-usdt-perp"),
                        SimpleNamespace(instrument_id="empty", venue="GATEIO", asset_class="PERP"),
                    ]
                ),
            )
            worker = module.PrecomputeWorker()
            fetch = AsyncMock(side_effect=[False, True])
            monkeypatch.setattr(worker, "_refresh_one_close_aligned", fetch)
            target = ms("2026-11-25T00:00:00")
            fired = set()
            pending = set()

            async def tick(cold=False):
                await worker._enqueue_close_aligned_refresh(
                    repo, fired=fired, pending=pending, cold_start=cold
                )

            await tick(cold=True)
            fetch.assert_awaited_once_with(instrument_id="btc", timeframe="4h", target=target)
            assert not fired and pending == {("btc", "4h", target)}
            now = ms("2026-11-25T07:00:00")
            await tick()
            assert fetch.await_count == 2 and not pending
            assert fired == {("btc", "4h", target)}
            await tick()
            assert fetch.await_count == 2
            # A fresh process recognizes both legacy second precision and a
            # post-close reconfirmation of an unchanged intrabar observation.
            await session.execute(
                text(
                    "INSERT INTO market_candles VALUES ('btc','4h',"
                    "'2026-11-25 00:00:00','2026-11-25 00:01:00','2026-11-25 04:02:00')"
                )
            )
            fired.clear()
            await tick(cold=True)
            assert fetch.await_count == 2
            # At midnight, daily is due but has no archive. No call may target it.
            now = ms("2026-11-25T00:03:00")
            fired.clear()
            await tick()
            assert fetch.await_count == 2 and fired == {("btc", "4h", ms("2026-11-24T20:00:00"))}
    finally:
        await engine.dispose()
