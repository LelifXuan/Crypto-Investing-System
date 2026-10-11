from __future__ import annotations

import asyncio
import contextlib
import logging

from app.core.config import settings
from app.repositories.market_repository import MarketRepository
from app.services.market_events_feed import MarketEventFeedService

logger = logging.getLogger(__name__)


class MarketEventFeedWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()

    async def start(self) -> None:
        if not settings.market_events_feed_enabled or self._task is not None:
            return
        self._stopping.clear()
        self._task = asyncio.create_task(self._run_loop(), name="market-events-feed-worker")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stopping.set()
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def run_once(self) -> int:
        # 2026-10-11（翻译提效批）：不再外层持有 writer session——
        # sync_default_feeds 内部按源使用短写会话（§九.4），网络抓取全程无锁。
        # repository 仅保留构造签名兼容，同步路径自己管理会话。
        service = MarketEventFeedService(MarketRepository(None))
        return await service.sync_default_feeds()

    async def _run_loop(self) -> None:
        empty_streak = 0
        while not self._stopping.is_set():
            try:
                count = await self.run_once()
                logger.info("market events feed synced %s items", count)
                if count:
                    empty_streak = 0
                else:
                    # count=0 表示全部源都没抓到条目（去重命中的既有事件仍会
                    # 计数，因此 0 是"全失败"而非"无新内容"）。
                    empty_streak += 1
                    logger.warning(
                        "market events feed synced 0 items (empty streak=%s)", empty_streak
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover
                empty_streak += 1
                logger.exception("market events feed worker failed: %s", exc)
            await asyncio.sleep(self._next_poll_delay(empty_streak))

    @staticmethod
    def _next_poll_delay(empty_streak: int) -> float:
        """2026-10-11（UI 全局审查）：全源空抓取（典型场景：启动窗口网络
        尚未就绪，7 源瞬态全失败）时快速重试——此前固定等满轮询间隔
        （默认 1800s），事件页会空置半小时。指数退避 60s 起步翻倍，上限
        poll_seconds；任一非空轮次复位。"""
        if empty_streak <= 0:
            return float(settings.market_events_poll_seconds)
        base = 60 * (2 ** (empty_streak - 1))
        return float(min(settings.market_events_poll_seconds, base))


market_event_feed_worker = MarketEventFeedWorker()
