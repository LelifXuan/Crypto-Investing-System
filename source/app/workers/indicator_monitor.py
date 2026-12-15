from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.core.db import db_manager
from app.repositories.market_repository import MarketRepository
from app.services.indicator_monitoring import IndicatorMonitoringService
from app.services.macro.sync_pipeline import run_macro_sync
from app.services.trading_workspace.instrument_universe import RETIRED_CRYPTO_INSTRUMENT_IDS
from app.services.us_stock_references import US_STOCK_IDS

UTC = timezone.utc
logger = logging.getLogger(__name__)
STALE_REFRESH_MAX_AGE = timedelta(days=1)
# §九.4 锁跨度上界（2026-10-11 翻译提效批）：阶段内 provider 挂起（如
# DefiLlama / 技术指标源无内层超时）时，wait_for 强制取消并释放 writer
# session——写锁最久被单个阶段占用这么久，不会无限期饿死翻译/事件/策略写入。
# 宏观阶段的兜底上限必须与 run_macro_sync 的整批超时
# （settings.macro_sync_batch_timeout_seconds，默认 180s）对齐，防止外层
# wait_for 比内层整批超时更早/更晚而产生口径漂移（I2 超时对齐）。
MACRO_SYNC_PHASE_TIMEOUT_SECONDS = 180
ONCHAIN_SYNC_PHASE_TIMEOUT_SECONDS = 120
TECHNICAL_SYNC_PHASE_TIMEOUT_SECONDS = 90


class IndicatorMonitorWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stopping: asyncio.Event | None = None

    async def start(self) -> None:
        if not settings.monitoring_scheduler_enabled or self._task is not None:
            return
        async with db_manager.writer_session() as session:
            service = IndicatorMonitoringService(MarketRepository(session))
            await service.seed_defaults()
        self._stopping = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="indicator-monitor-worker")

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

    async def _run_loop(self) -> None:
        while self._stopping is not None and not self._stopping.is_set():
            try:
                if settings.worker_profile.lower() == "desktop_light":
                    await self._run_lightweight_refresh()
                else:
                    async with db_manager.writer_session() as session:
                        service = IndicatorMonitoringService(MarketRepository(session))
                        results = await service.run_due_policies(datetime.now(timezone.utc))
                    if results:
                        logger.info(
                            "indicator monitor policies committed: policies=%s observations=%s",
                            len(results),
                            sum(result.rows_written for result in results),
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover
                logger.exception("indicator monitor worker failed: %s", exc)
            sleep_seconds = (
                settings.monitoring_stale_refresh_check_seconds
                if settings.worker_profile.lower() == "desktop_light"
                else settings.monitoring_scheduler_poll_seconds
            )
            await asyncio.sleep(sleep_seconds)

    async def _run_lightweight_refresh(self) -> None:
        """desktop_light 周期刷新（§九.4 会话边界，2026-10-11 翻译提效批）。

        此前整轮刷新（macro 网络同步 + onchain 网络同步 + 逐品种 technical
        网络同步）包在同一个 writer session 里，冷库首轮把全局写锁持有数
        分钟——翻译落库、事件入库、策略审计写入全部排队饿死。现在过期判定
        走读会话，每个同步阶段用独立短 writer session，锁跨度收敛到单阶段
        （秒级），阶段之间锁必然释放。
        """
        now = datetime.now(timezone.utc)
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            macro_latest = await repository.list_indicator_observations(category="macro", limit=1)
            onchain_latest = await repository.list_indicator_observations(
                category="onchain", limit=1
            )
            stale_instruments = await self._stale_instruments(repository, now)

        if not macro_latest or self._is_stale(macro_latest[0].observation_ts, now):
            logger.info("indicator monitor lightweight refresh: syncing macro observations")
            try:

                async def _macro_phase() -> None:
                    # T1/I2：run_macro_sync 的 prepare 在无 writer 会话下取源，
                    # 只有短 publish 事务落库——宏观网络外呼不再包在写锁内。
                    # 整批由 macro_sync_batch_timeout_seconds 有界约束；取消、
                    # 超时或数据库错误时不写入任何来源，全部保留旧快照。
                    await run_macro_sync(database=db_manager)

                await asyncio.wait_for(_macro_phase(), timeout=MACRO_SYNC_PHASE_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                logger.warning(
                    "indicator monitor lightweight refresh: macro sync timed out "
                    "(writer session released)"
                )
            except Exception as exc:  # pragma: no cover
                logger.warning("indicator monitor lightweight refresh: macro sync failed: %s", exc)

        if not onchain_latest or self._is_stale(onchain_latest[0].observation_ts, now):
            logger.info("indicator monitor lightweight refresh: syncing on-chain observations")
            try:

                async def _onchain_phase() -> None:
                    async with db_manager.writer_session() as session:
                        await IndicatorMonitoringService(MarketRepository(session)).sync_onchain()

                await asyncio.wait_for(_onchain_phase(), timeout=ONCHAIN_SYNC_PHASE_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                logger.warning(
                    "indicator monitor lightweight refresh: on-chain sync phase timed out "
                    "(writer session released)"
                )
            except Exception as exc:  # pragma: no cover
                logger.warning(
                    "indicator monitor lightweight refresh: on-chain sync failed: %s", exc
                )

        for instrument_id in stale_instruments:
            logger.info(
                "indicator monitor lightweight refresh: syncing technical observations for %s",
                instrument_id,
            )
            try:

                async def _technical_phase(instrument_id: str) -> None:
                    async with db_manager.writer_session() as session:
                        service = IndicatorMonitoringService(MarketRepository(session))
                        await service.sync_technical(instrument_id)

                await asyncio.wait_for(
                    _technical_phase(instrument_id),
                    timeout=TECHNICAL_SYNC_PHASE_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "indicator monitor lightweight refresh: technical sync timed out for %s "
                    "(writer session released)",
                    instrument_id,
                )
            except Exception as exc:  # pragma: no cover
                logger.warning(
                    "indicator monitor lightweight refresh: technical sync failed for %s: %s",
                    instrument_id,
                    exc,
                )

    @staticmethod
    async def _stale_instruments(repository: MarketRepository, now: datetime) -> list[str]:
        stale: list[str] = []
        for instrument in await repository.list_instruments():
            if instrument.instrument_id in RETIRED_CRYPTO_INSTRUMENT_IDS | US_STOCK_IDS:
                continue
            technical_latest = await repository.list_indicator_observations(
                category="technical",
                instrument_id=instrument.instrument_id,
                limit=1,
            )
            if technical_latest and not IndicatorMonitorWorker._is_stale(
                technical_latest[0].observation_ts, now
            ):
                continue
            stale.append(instrument.instrument_id)
        return stale

    @staticmethod
    def _is_stale(ts: datetime, now: datetime) -> bool:
        value = ts if ts.tzinfo else ts.replace(tzinfo=UTC)
        return value < now - STALE_REFRESH_MAX_AGE


indicator_monitor_worker = IndicatorMonitorWorker()
