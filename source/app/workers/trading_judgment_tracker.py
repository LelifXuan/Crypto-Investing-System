"""J1 后台追踪 worker（C67：零手填复盘 / 无浏览器也持续推进）。

职责单一：定期把**已发布判断**沿后续**已闭合 K 线**推进，追加结果事实
（triggered / expired_no_trigger / invalidated / target_hit / stop_hit /
path_ambiguous / observation_exhausted）。它不做发布、不算指标、不发网络请求。

为什么必须是一个独立 worker，而不是在 GET 里推进：

- C67 要求"页面关掉也继续追踪"。GET 是只读语义（AGENTS §九.3：请求路径只读
  已发布快照），在 GET 里写事实既违反只读合同，也会因为"没人访问"而停摆。
- 进程重启后要能恢复：所有状态在 ``tw_judgment_tracking``（游标 + 租约），
  没有内存里的"进行中"清单。

写边界（AGENTS §九.4 单写者）：

- 读 K 线走普通 ``db_manager.session()``（只读）；
- 推进一条判断的各次 ``track_judgment`` 调用各自走 ``PublicationStore._write``
  （进程内 writer 锁 + 独立短事务）；
- 本 worker **不**在一个 writer 事务里遍历所有判断：一条判断一根 K 线一个短
  事务，锁跨度可控，不会饿死发布/翻译/事件写入。

幂等与崩溃恢复：

- 事实表 ``UNIQUE (judgment_id, bar_open_ms)``：同一判断同一根 K 线最多一条；
- 游标只前进：``bar_open_ms > cursor_bar_open_ms``；
- 启动时 ``recover_interrupted`` 把上次进程遗留的 ``running`` 退回可重做状态
  （重做幂等，已写事实靠唯一键挡住），并把升级前已留存的判断补上游标行。

开关：``settings.worker_profile``（``none``/``off``/``disabled`` 全部跳过，与
其他 worker 一致），轮询间隔默认 300s（日线级别不需要更密；4h 视图足够）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.config import settings
from app.core.db import db_manager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle
from app.repositories.market_repository import is_okx_spot, okx_daily_open
from app.services.trading_workspace.history_assembly import verified_closed_row
from app.services.trading_workspace.profiles import map_catalog_instrument
from app.services.trading_workspace.publication import (
    JudgmentBar,
    JudgmentTracker,
    judgment_bar_duration_ms,
    judgment_bar_interval,
)

logger = logging.getLogger(__name__)

#: 默认轮询间隔（秒）。日线/周线判断不需要分钟级轮询；4h 也远大于此。
DEFAULT_POLL_SECONDS = 300
#: 单轮最多推进多少条判断（避免一次长时间占用 CPU / 长时间连续抢写锁）。
DEFAULT_BATCH_LIMIT = 200
#: 单条判断一次最多回放多少根 K 线（防止历史缺口导致单条吃满整轮）。
DEFAULT_MAX_BARS_PER_JUDGMENT = 500


class TradingJudgmentTrackerWorker:
    """周期推进已留存判断的追踪结果（不发布、不抓源、不改写历史）。"""

    def __init__(
        self,
        *,
        poll_seconds: int | None = None,
        batch_limit: int = DEFAULT_BATCH_LIMIT,
        max_bars_per_judgment: int = DEFAULT_MAX_BARS_PER_JUDGMENT,
        tracker: JudgmentTracker | None = None,
    ) -> None:
        self._task: asyncio.Task | None = None
        self._stopping: asyncio.Event | None = None
        self._poll_seconds = int(
            poll_seconds
            if poll_seconds is not None
            else getattr(settings, "trading_judgment_tracker_poll_seconds", DEFAULT_POLL_SECONDS)
        )
        self._batch_limit = max(1, int(batch_limit))
        self._max_bars = max(1, int(max_bars_per_judgment))
        self._tracker = tracker
        self._after_id: str | None = None
        self._recovery_pending = False
        self.stats: dict[str, int] = {
            "rounds": 0,
            "judgments_advanced": 0,
            "events_written": 0,
            "recovered": 0,
            "failures": 0,
        }

    # -- 生命周期 ---------------------------------------------------------

    @property
    def tracker(self) -> JudgmentTracker:
        if self._tracker is None:
            # 与发布链路共用默认 store（生产即 db_manager）；测试注入自定义
            # tracker（独立临时库）时不碰全局单例。
            from app.services.trading_workspace.publication import PublicationStore

            self._tracker = JudgmentTracker(PublicationStore())
        return self._tracker

    async def start(self) -> None:
        profile = settings.worker_profile.lower()
        if profile in {"none", "off", "disabled"} or self._task is not None:
            return
        self._recovery_pending = True
        try:
            await self._recover()
        except Exception:  # noqa: BLE001
            self.stats["failures"] += 1
            logger.exception("trading judgment tracker: startup recovery failed")
        self._stopping = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="trading-judgment-tracker")
        logger.info(
            "trading judgment tracker: started (poll=%ss batch=%d)",
            self._poll_seconds,
            self._batch_limit,
        )

    async def _recover(self) -> None:
        # Both operations are idempotent. Retry if the second fails after
        # the first committed, without losing the already recovered count.
        recovered = await self.tracker.recover_interrupted()
        self.stats["recovered"] += recovered
        backfilled = await self.tracker.ensure_tracking_rows()
        self._recovery_pending = False
        logger.info("trading judgment tracker: recovered=%d backfilled=%d", recovered, backfilled)

    async def stop(self) -> None:
        if self._task is None:
            return
        if self._stopping is not None:
            self._stopping.set()
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        self._stopping = None

    # -- 主循环 -----------------------------------------------------------

    async def _run_loop(self) -> None:
        while self._stopping is not None and not self._stopping.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 —— 单轮失败不终止 worker
                self.stats["failures"] += 1
                logger.exception("trading judgment tracker round failed: %s", exc)
            await asyncio.sleep(self._poll_seconds)

    async def run_once(self) -> dict[str, int]:
        """跑一轮：读待推进判断 → 按级别取已闭合 K 线 → 逐条推进。

        返回本轮计数（便于测试与运行观测）。**不**抛业务异常到调用方：单条
        判断失败只记日志并跳过，因为一条坏判断不该阻塞其余判断的追踪。
        """
        tracker = self.tracker
        await tracker.ensure_schema()
        if self._recovery_pending:
            await self._recover()
        # Page by immutable identity. Waiting/failed rows need no fabricated
        # progress, and active rows cannot change their order as they advance.
        # One lookahead row distinguishes the last full batch from a partial pass.
        rows = await tracker.pending_rows(limit=self._batch_limit + 1, after_id=self._after_id)
        if not rows and self._after_id is not None:
            rows = await tracker.pending_rows(limit=self._batch_limit + 1)
        if len(rows) > self._batch_limit:
            rows = rows[: self._batch_limit]
            self._after_id = str(rows[-1]["judgment_id"])
        else:
            self._after_id = None
        self.stats["rounds"] += 1
        advanced = 0
        events = 0
        if not rows:
            return {"judgments": 0, "advanced": 0, "events": 0}
        now = datetime.now(UTC)
        windows = {}
        for row in rows:
            judgment_id = str(row["judgment_id"])
            try:
                interval = judgment_bar_interval(str(row["horizon"]))
                if interval is None:
                    continue
                duration = timedelta(milliseconds=judgment_bar_duration_ms(interval))
                as_of = _as_utc(row["judgment_as_of"])
                cursor_ms = row["cursor_bar_open_ms"]
                after = as_of - duration if as_of else None
                if cursor_ms is not None:
                    cursor = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=cursor_ms)
                    after = max(cursor, after) if after else cursor
                key = (row["instrument_id"], interval, after)
                if key not in windows:
                    windows[key] = await self._load_bars(*key, now=now)
                bars = windows[key]
                if not bars:
                    continue
                result = await tracker.track_judgment(
                    judgment_id, bars, price_source=bars[0].source
                )
            except Exception as exc:  # noqa: BLE001
                self.stats["failures"] += 1
                logger.exception(
                    "trading judgment tracker: advance failed for %s: %s",
                    judgment_id,
                    exc,
                )
                continue
            if result.get("applied_bars"):
                advanced += 1
                self.stats["judgments_advanced"] += 1
            written = len(result.get("events") or ())
            if written:
                events += written
                self.stats["events_written"] += written
            if result.get("terminal_kind"):
                logger.info(
                    "trading judgment tracker: %s -> %s",
                    judgment_id,
                    result["terminal_kind"],
                )
        return {"judgments": len(rows), "advanced": advanced, "events": events}

    async def _load_bars(
        self, instrument_id: str, interval: str, after: datetime | None, *, now: datetime
    ) -> list[JudgmentBar]:
        """从判断游标向前取一批。等待确认的根不能随最新窗口滑出。"""
        candle = MarketCandle
        stmt = (
            select(
                candle.ts_open,
                candle.high,
                candle.low,
                candle.close,
                candle.source,
                candle.created_at,
                candle.closed_confirmed_at,
            )
            .where(candle.instrument_id == instrument_id, candle.timeframe == interval)
            .order_by(candle.ts_open, candle.candle_id)
            .limit(self._max_bars)
        )
        if after is not None:
            stmt = stmt.where(candle.ts_open > after)
        async with db_manager.session() as session:
            catalog = await session.get(Instrument, instrument_id)
            if interval == "1d" and is_okx_spot(catalog):
                # Match the workspace archive before LIMIT, even for a one-bar batch.
                stmt = stmt.where(
                    candle.source == "okx:history-candles", okx_daily_open(candle.ts_open, 0)
                )
            rows = (await session.execute(stmt)).mappings().all()
            identity = map_catalog_instrument(catalog).instrument if catalog is not None else None
        return _confirmed_bars(
            rows,
            interval=interval,
            now=now,
            after=after,
            continuous=identity is not None and identity.calendar_id == "crypto-24x7",
        )


def _confirmed_bars(
    rows, *, interval: str, now: datetime, after: datetime | None, continuous: bool
) -> list[JudgmentBar]:
    duration = timedelta(milliseconds=judgment_bar_duration_ms(interval))
    out: list[JudgmentBar] = []
    for row in rows:
        ts_open = _as_utc(row["ts_open"])
        if ts_open is None:
            break
        open_ms = int(ts_open.timestamp() * 1000)
        close_at = ts_open + duration
        # Stop at the first pending close. Advancing the cursor past this row
        # would permanently skip its trigger/stop when the source confirms it.
        # A continuous series must include the whole path from the last cursor.
        # Session calendars can have planned closures, so their gaps need a calendar.
        if continuous and after is not None and ts_open - after > duration:
            break
        receipt_clocks = {}
        for key in ("created_at", "closed_confirmed_at"):
            stamp = _as_utc(row.get(key))
            if stamp is not None and stamp <= now:
                receipt_clocks[key] = stamp
        if close_at > now or not receipt_clocks:
            break
        if not verified_closed_row({"ts_open": ts_open, **receipt_clocks}, bar_interval=interval):
            break
        after = ts_open
        out.append(
            JudgmentBar(
                open_ms=open_ms,
                open_at=ts_open,
                close_at=close_at,
                high=row["high"],
                low=row["low"],
                close=row["close"],
                source=None if row["source"] is None else str(row["source"]),
            )
        )
    return out


def _as_utc(value) -> datetime | None:
    """归档时间列 → UTC-aware（naive 按 UTC 解释，与端点同一口径）。

    走 ``text()`` 的原始 SQL 在 SQLite 上把 ``DateTime`` 列读成字符串
    （``'2026-11-17 00:00:00.000000'``），SQLAlchemy 的类型转换只对 ORM/``select``
    生效。两种形态都要接受，否则整批 K 线会被静默跳过——那正是"页面看着正常、
    追踪永远不动"的隐形故障。
    """
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    try:
        return value.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None


trading_judgment_tracker_worker = TradingJudgmentTrackerWorker()
