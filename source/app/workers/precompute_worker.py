from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, select

from app.core.config import settings
from app.core.db import db_manager
from app.db.models.market import MarketCandle
from app.repositories.market_repository import MarketRepository, is_okx_spot, okx_daily_open
from app.schemas.market import PrecomputeHintRequest
from app.services.analysis_bundle import AnalysisBundleService, limit_for_view_window
from app.services.market_candle_refresh import (
    CandleRefreshUnavailable,
    PreparedCandleRefresh,
    prepare_candle_refresh,
)
from app.services.network.gate_history import gate_history_connections
from app.services.okx_market_candles import chart_history_connections
from app.services.precompute import PrecomputeTask, precompute_service
from app.services.recent_chart_inputs import ChartInputReceipt
from app.services.storage_maintenance import StorageMaintenanceService
from app.services.trading_workspace.instrument_universe import RETIRED_CRYPTO_INSTRUMENT_IDS
from app.services.us_stock_references import US_STOCK_IDS

logger = logging.getLogger(__name__)

# Bound a task even when its upstream source does not return.
PRECOMPUTE_TASK_TIMEOUT_SECONDS = 180

# Periodic cache refresh: these page × candidate × timeframe combos are
# re-enqueued at low priority on a fixed interval so caches stay warm even
# when no user is browsing the app.
#
# The former 120-second producer generated more work than the single SQLite
# writer could drain (observed queue depth 153). FAST now runs every 10 min,
# SLOW every two hours, and each hint pins its candidate to avoid related-task
# fan-out. Scan publication has its own timer and reads published inputs;
# it never waits behind the precompute task queue.
_PERIODIC_REFRESH_PLAN_FAST = (
    ("analysis", ["analysis"], ("1h",)),
    ("structure", ["structure"], ("1h",)),
)

_PERIODIC_REFRESH_PLAN_MEDIUM = (("strategy", ["strategy"], ("1h",)),)

# 低频刷新：1d/1w 缓存 TTL 长（36h/9d），无需频繁入队
_PERIODIC_REFRESH_PLAN_SLOW = (
    ("analysis", ["analysis"], ("4h",)),
    ("structure", ["structure"], ("4h",)),
    ("strategy", ["strategy"], ("4h", "1d", "1w")),
    ("strategy", ["market_context"], ("1d",)),
    ("monitoring", ["monitoring"], ("1d",)),
)


# ---------------------------------------------------------------------------
# 只在已有归档的研究周期刷新行情。覆盖与收盘确认均以数据库为准。
CLOSE_ALIGNED_TIMEFRAMES: tuple[str, ...] = ("4h", "1d", "1w")

# 收盘后多久内允许触发。窗口要覆盖「收盘瞬间 provider 可能还没出终值」的延迟，
# 但必须远小于一个周期，否则下一根都快收了还在补上一根。
CLOSE_ALIGNED_WINDOW_SECONDS = 20 * 60

# 检查节拍（秒）。20 分钟窗口 / 60 秒节拍 ⇒ 至少 20 次机会，足够覆盖 provider 延迟。
CLOSE_ALIGNED_CHECK_SECONDS = 60


def _utc_ms(value: object) -> int | None:
    """归档时间列 → epoch ms，**naive 一律按 UTC 解释**。

    2026-11-25 实测 bug：直接对 SQLite 读回的 naive ``datetime`` 调
    ``.timestamp()`` 会按**本机时区**解释。在 UTC+8 的开发机上，11-25 04:00 的
    4h 开盘被算成 11-24 20:00，于是「这根是否已收盘」整体错判 8 小时——
    补漏探测把已经确认的根当成待补，每次重启都重复刷新同一根。

    与 ``history_assembly._archive_utc`` 同一口径：SQLite 的
    ``DateTime(timezone=True)`` 不保存 tzinfo，写库路径一律写 UTC。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        stamp = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return int(stamp.timestamp() * 1000)
    try:
        text = str(value).replace(" ", "T").replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


def bar_duration_seconds(timeframe: str) -> int | None:
    """周期 → 秒。与 ``history_assembly.BAR_INTERVAL_DURATION_MS`` 同一口径。"""
    from app.services.trading_workspace.history_assembly import (
        BAR_INTERVAL_DURATION_MS,
    )

    ms = BAR_INTERVAL_DURATION_MS.get(timeframe)
    return None if ms is None else int(ms // 1000)


def last_closed_bar_open_ms(
    timeframe: str, *, now_ms: int, anchor_ms: int | None = None
) -> int | None:
    """沿已有归档的开盘相位取最近闭合根。默认周线从周一开始。"""
    duration = bar_duration_seconds(timeframe)
    if duration is None:
        return None
    step = duration * 1000
    if anchor_ms is None:
        anchor_ms = 4 * 86_400_000 if timeframe == "1w" else 0
    return now_ms - (now_ms - anchor_ms) % step - step


def close_aligned_due(timeframe: str, *, now_ms: int, anchor_ms: int | None = None) -> bool:
    duration = bar_duration_seconds(timeframe)
    if duration is None:
        return False
    target = last_closed_bar_open_ms(timeframe, now_ms=now_ms, anchor_ms=anchor_ms)
    return now_ms - (target + duration * 1000) < CLOSE_ALIGNED_WINDOW_SECONDS * 1000


def _retry_series(iid: str, tf: str, target: int) -> tuple[str, str, int]:
    # Follow delayed closes across a rollover, but never cross daily calendars.
    return iid, tf, target % 86_400_000 if tf == "1d" else 0


async def _confirmed_close(
    session, iid: str, tf: str, target: int, now_ms: int, *, source: str | None = None
) -> bool:
    """查询目标根本身。SQLite 旧行的秒精度字符串可能没有小数部分。"""
    stamp = datetime.fromtimestamp(target // 1000, UTC)
    stmt = select(
        MarketCandle.ts_open,
        MarketCandle.created_at,
        MarketCandle.closed_confirmed_at,
    ).where(
        MarketCandle.instrument_id == iid,
        MarketCandle.timeframe == tf,
        MarketCandle.ts_open > stamp - timedelta(milliseconds=1),
        MarketCandle.ts_open < stamp + timedelta(milliseconds=1),
    )
    if source is not None:
        stmt = stmt.where(MarketCandle.source == source)
    rows = (await session.execute(stmt)).all()
    closed = target + bar_duration_seconds(tf) * 1000
    return any(
        _utc_ms(opened) == target
        and any(
            ms is not None and closed <= ms <= now_ms
            for ms in (_utc_ms(received), _utc_ms(confirmed))
        )
        for opened, received, confirmed in rows
    )


class _ChartReadExpired(Exception):
    """Roll back the tentative publication before acquiring outside the writer."""


class PrecomputeWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._scan_task: asyncio.Task | None = None
        self._close_aligned_task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self._chart_reads: dict[tuple[str, str], tuple[str, ChartInputReceipt]] = {}

    async def start(self) -> None:
        if not settings.precompute_enabled or self._task is not None:
            return
        self._stopping.clear()
        self._task = asyncio.create_task(self._run_loop(), name="precompute-worker")
        self._scan_task = asyncio.create_task(self._run_scan_loop(), name="strategy-scan-publisher")
        # 收盘对齐刷新是**独立协程**，不挂在主循环上。
        #
        # 2026-11-25 实测：写在主循环里时，一个 research_price 任务（OKX 不可达、
        # 连续重试 + 15s 超时）就能把它挡住几十分钟——因为主循环是
        # "取任务 → await 执行完 → 再检查"。独立 task 才能保证"每个周期收盘后
        # 一次"这个节拍不被别的长任务吞掉。
        if settings.close_aligned_refresh_enabled and settings.research_external_reads_enabled:
            self._close_aligned_task = asyncio.create_task(
                self._run_close_aligned_loop(), name="close-aligned-refresh"
            )

    async def stop(self) -> None:
        if self._task is None:
            self._chart_reads.clear()
            return
        self._stopping.set()
        self._task.cancel()
        for extra in (self._scan_task, self._close_aligned_task):
            if extra is not None:
                extra.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        for extra in (self._scan_task, self._close_aligned_task):
            if extra is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await extra
        self._task = None
        self._scan_task = None
        self._chart_reads.clear()

    def _remember_chart_read(self, task: PrecomputeTask, prepared: PreparedCandleRefresh) -> None:
        # Stock matrix reads use the same native OKX inputs as a foreground
        # chart. A cache hit (including the writer-side recheck) confirms no bars.
        if task._idle_cache_hit or not (
            task.automatic_chart_read
            or task.manual_chart_refresh
            or (task.idle_analysis and task.instrument_id in US_STOCK_IDS)
        ):
            return
        receipt = ChartInputReceipt.capture(prepared)
        if receipt and receipt.current(datetime.now(UTC)):
            if len(self._chart_reads) >= 32:
                self._chart_reads.pop(next(iter(self._chart_reads)))
            self._chart_reads[prepared.instrument_id, prepared.timeframe] = task.page_type, receipt

    async def _reuse_chart_read(self, task: PrecomputeTask) -> bool:
        if not task.instrument_id or not task.timeframe:
            return False
        key = task.instrument_id, task.timeframe
        recent = self._chart_reads.get(key)
        if not recent:
            return False
        previous_page, receipt = recent
        if (
            not task.automatic_chart_read
            or previous_page == task.page_type
            or not receipt.current(datetime.now(UTC))
        ):
            return False
        analysis = task.page_type == "analysis"
        if not analysis:
            await precompute_service.wait_for_selected_structure(task)
        required = (
            limit_for_view_window(task.timeframe, task.view_window or "default")
            if analysis
            else 220
        )
        try:
            async with db_manager.writer_session() as session:
                repository = MarketRepository(session)
                prepared = await receipt.read(repository, *key, required)
                if prepared is None or not task.automatic_chart_read:
                    return False
                await precompute_service._execute_task(
                    repository,
                    task,
                    analysis_inputs=prepared if analysis else None,
                    structure_inputs=None if analysis else prepared,
                )
                if not receipt.current(datetime.now(UTC)):
                    raise _ChartReadExpired
        except _ChartReadExpired:
            return False
        task.reused_chart_inputs = True
        logger.info(
            "chart inputs reused page=%s instrument=%s timeframe=%s bars=%s",
            task.page_type,
            *key,
            len(prepared.candles),
        )
        return True

    async def _run_task(self, task: PrecomputeTask) -> None:
        try:
            await self._execute_once(task)
        except ValueError as exc:
            conflict = exc if isinstance(exc, CandleRefreshUnavailable) else exc.__cause__
            if not (
                task.reason == "startup_critical_snapshot"
                and isinstance(conflict, CandleRefreshUnavailable)
                and conflict.code == "candles_changed_during_refresh"
            ):
                raise
            # A workspace may have published these bars while the reference page
            # was fetching. Re-read and prepare once after the writer rolled back.
            logger.info("startup input changed; preparing %s again", task.cache_key)
            await self._execute_once(task)

    async def _execute_once(self, task: PrecomputeTask) -> None:
        if task.page_type == "macro":
            # Desktop light has no indicator worker. Its existing macro job
            # must fetch observations before rebuilding the read-only overview.
            # The sync pipeline owns short writer transactions; network stays
            # outside the writer held by snapshot publication below.
            from app.services.macro.sync_pipeline import run_macro_sync
            from app.services.macro_overview import MacroOverviewService

            await run_macro_sync(database=db_manager)
            async with db_manager.session() as session:
                overview = await MacroOverviewService(MarketRepository(session)).build_overview()
            async with db_manager.writer_session() as session:
                await precompute_service._execute_task(
                    MarketRepository(session), task, macro_overview=overview
                )
            logger.info("macro precompute collected observations and published overview")
            return
        if task.page_type == "btc_derivatives":
            # The collector waits on network and publishes through its own writer.
            await precompute_service._execute_task(None, task)
            return
        stock_warmup = task.idle_analysis and task.instrument_id in US_STOCK_IDS
        if (
            not stock_warmup
            and task.page_type in {"analysis", "structure"}
            and task.instrument_id
            and task.timeframe
        ):
            # Consume the evidence once. Neither local calculation nor a failed
            # manual attempt can extend the previous provider confirmation.
            try:
                if await self._reuse_chart_read(task):
                    return
            finally:
                self._chart_reads.pop((task.instrument_id, task.timeframe), None)
        if task.page_type == "analysis" and task.instrument_id and task.timeframe:
            async with db_manager.session() as session:
                service = AnalysisBundleService(MarketRepository(session))
                if task.reuse_fresh_analysis:
                    existing = await service.get_bundle(
                        task.instrument_id, task.timeframe, task.view_window or "default"
                    )
                    if task.can_skip_analysis_refresh(existing):
                        return
                if stock_warmup:
                    # Leave a prior receipt intact on a read-only cache hit,
                    # without renewing it. A real fetch supersedes it even on failure.
                    self._chart_reads.pop((task.instrument_id, task.timeframe), None)
                prepared = await service.prepare_inputs(
                    task.instrument_id, task.timeframe, task.view_window or "default"
                )
            async with db_manager.writer_session() as session:
                await precompute_service._execute_task(
                    MarketRepository(session), task, analysis_inputs=prepared
                )
            self._remember_chart_read(task, prepared)
            return
        if task.page_type == "alerts" and task.instrument_id and task.timeframe:
            async with db_manager.session() as session:
                prepared = await prepare_candle_refresh(
                    MarketRepository(session), task.instrument_id, task.timeframe, 220
                )
            async with db_manager.writer_session() as session:
                await precompute_service._execute_task(
                    MarketRepository(session), task, alert_inputs=prepared
                )
            logger.info(
                "alerts precompute published instrument=%s timeframe=%s",
                task.instrument_id,
                task.timeframe,
            )
            return
        if task.page_type == "structure" and task.instrument_id and task.timeframe:
            was_manual = task.manual_chart_refresh
            if task.reason == "neckline_history":
                # Adjacent-timeframe history only changes band refinement. Reuse
                # the fresh published parent window instead of fetching the same
                # parent candles from the provider again. Missing/stale caches
                # fall through to the normal acquisition path below.
                from app.services.structure import StructureSnapshotService

                async with db_manager.writer_session() as session:
                    reused = None
                    if not task.manual_chart_refresh:
                        reused = await StructureSnapshotService(
                            MarketRepository(session)
                        ).persist_bundle_from_published(
                            task.instrument_id,
                            task.timeframe,
                            include_geometry=True,
                            candles_limit=220,
                        )
                if reused is not None:
                    logger.info(
                        "structure neckline history reused published parent "
                        "instrument=%s timeframe=%s snapshot=%s",
                        task.instrument_id,
                        task.timeframe,
                        reused.snapshot.snapshot_version if reused.snapshot else None,
                    )
                    return
            async with db_manager.session() as session:
                repository = MarketRepository(session)
                if task.reason in {"startup_critical_snapshot", "daily_first_page_access"}:
                    from app.services.structure import StructureSnapshotService

                    existing = await StructureSnapshotService(repository).get_bundle(
                        task.instrument_id, task.timeframe, include_geometry=True, candles_limit=220
                    )
                    if existing.cache_state == "fresh" and existing.freshness_state == "fresh":
                        return
                prepared = await prepare_candle_refresh(
                    repository, task.instrument_id, task.timeframe, 221
                )
            # Only the provider reads may overlap. Parent neckline refinement
            # reads the selected chart's committed candles in its own transaction.
            if await precompute_service.wait_for_selected_structure(task):
                receipt = ChartInputReceipt.capture(prepared)
                joined = task.manual_chart_refresh and not was_manual
                if joined or not receipt or not receipt.current(datetime.now(UTC)):
                    # A new close, expired evidence or a manual join requires
                    # a normal acquisition after the selected chart releases.
                    async with db_manager.session() as session:
                        prepared = await prepare_candle_refresh(
                            MarketRepository(session), task.instrument_id, task.timeframe, 221
                        )
            async with db_manager.writer_session() as session:
                await precompute_service._execute_task(
                    MarketRepository(session), task, structure_inputs=prepared
                )
            self._remember_chart_read(task, prepared)
            logger.info(
                "structure precompute completed instrument=%s timeframe=%s",
                task.instrument_id,
                task.timeframe,
            )
            return
        if task.page_type == "strategy_unified" and task.instrument_id:
            # T5-residual 清偿：构建在读 session（写锁外），发布在短 writer
            # 事务（写锁内无网络）。旧兜底分支全程持 writer 已移除。
            # T5-unified-lane（2026-11-28）：writer 阶段补齐 rebuild_job 同款
            # 「输入身份重查 + journal.apply」——此前该 lane 构建期经
            # StrategySignalService defer 的 setup/signal 事实从未落库。
            from app.services.strategy_unified.unified_service import UnifiedStrategyService
            from app.services.strategy_unified.write_journal import (
                InputIdentityRecorder,
                StrategyWriteJournal,
                verify_inputs_unchanged,
            )

            async with db_manager.session() as session:
                journal = StrategyWriteJournal()
                recorder = InputIdentityRecorder(MarketRepository(session))
                service = UnifiedStrategyService(
                    recorder,
                    write_journal=journal,
                    session_source=db_manager,
                )
                payload = await service.build_unified_strategy(
                    task.instrument_id,
                    force=task.reason != "strategy_bundle_published",
                )
            async with db_manager.writer_session() as session:
                repository = MarketRepository(session)
                # 输入漂移（StrategyInputChanged）原样上抛：process_next 失败通道
                # 登记任务，事务整体回滚保旧快照（与 rebuild_job 同语义）。
                await verify_inputs_unchanged(
                    repository,
                    recorder,
                    skip_cache_keys=journal.written_cache_keys,
                )
                await journal.apply(repository)
                await precompute_service._execute_task(repository, task, unified_payload=payload)
            logger.info(
                "strategy_unified precompute completed instrument=%s",
                task.instrument_id,
            )
            return
        if task.page_type == "strategy" and task.instrument_id and task.timeframe:
            # T5-residual 清偿（镜像 strategy_unified 分支）：构建在读 session
            # （写锁外，事实写入 defer 进 journal），writer 短事务做
            # 「journal.apply + 发布」——写锁内无网络。旧兜底分支全程持 writer
            # 做 cache_only 计算 + 发布，已移除。journal 无输入 pin 面，defer
            # intent 各自带写入时重查。
            from sqlalchemy.exc import SQLAlchemyError as _SQLAlchemyError

            from app.services.strategy_signal.service import StrategySignalService
            from app.services.strategy_unified.write_journal import (
                StrategyWriteJournal,
            )

            build_started = time.perf_counter()
            try:
                async with db_manager.session() as session:
                    journal = StrategyWriteJournal()
                    service = StrategySignalService(
                        MarketRepository(session),
                        write_journal=journal,
                    )
                    payload, started = await service.build_bundle_for_publish(
                        task.instrument_id, task.timeframe
                    )
            except _SQLAlchemyError:
                raise  # 事务已回滚关闭，交由任务失败通道处理。
            except Exception as build_error:
                async with db_manager.writer_session() as session:
                    await StrategySignalService(MarketRepository(session)).write_error_snapshot(
                        task.instrument_id,
                        task.timeframe,
                        reason=task.reason or "precompute",
                        started=build_started,
                        error=build_error,
                    )
                raise
            async with db_manager.writer_session() as session:
                repository = MarketRepository(session)
                await journal.apply(repository)
                await StrategySignalService(repository).publish_prebuilt_bundle(
                    task.instrument_id,
                    task.timeframe,
                    payload,
                    reason=task.reason or "precompute",
                    started=started,
                )
            await precompute_service.enqueue_hint(
                PrecomputeHintRequest(
                    current_page="strategy",
                    instrument_id=task.instrument_id,
                    timeframe="1d",
                    reason="strategy_bundle_published",
                    visible=False,
                    candidates=["strategy_unified"],
                    priority=9,
                )
            )
            logger.info(
                "strategy precompute completed instrument=%s timeframe=%s",
                task.instrument_id,
                task.timeframe,
            )
            return
        async with db_manager.writer_session() as session:
            await precompute_service._execute_task(MarketRepository(session), task)

    async def _save_failure(self, task: PrecomputeTask, error_text: str) -> None:
        # The failed task's transaction is already rolled back and closed.
        async with db_manager.writer_session() as session:
            await precompute_service._save_failure_snapshot(
                MarketRepository(session), task, error_text
            )

    @gate_history_connections()
    @chart_history_connections(max_idle=2)
    async def _run_loop(self) -> None:
        # Keep the extra reader scoped to this worker. Both paths use the
        # same task lifecycle, timeout and serialized writer transaction.
        charts = asyncio.create_task(self._serve_visible_charts(), name="precompute-visible-chart")
        try:
            await self._run_queue()
        finally:
            charts.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await charts

    async def _serve_visible_charts(self) -> None:
        while not self._stopping.is_set():
            await precompute_service.wait_for_visible_chart()
            try:
                processed = await asyncio.wait_for(
                    precompute_service.process_next(
                        None,
                        run_task=self._run_task,
                        save_failure=self._save_failure,
                        visible_during_warmup=True,
                    ),
                    timeout=PRECOMPUTE_TASK_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                logger.warning("visible chart timed out during concurrent acquisition")
                continue
            except Exception:
                logger.exception("visible chart precompute failed")
                processed = False
            if not processed:
                # CPU admission can decline an otherwise eligible chart.
                await asyncio.sleep(0.25)

    async def _run_queue(self) -> None:
        next_maintenance_at = 0.0
        # Reference pages still enqueue explicit jobs. Desktop light must not
        # manufacture unrelated background work ahead of the research queue.
        automatic_legacy_refresh = settings.worker_profile.lower() != "desktop_light"
        fast_interval = max(600, settings.cache_refresh_scan_seconds * 5)
        medium_interval = max(1800, settings.cache_refresh_scan_seconds * 15)
        slow_interval = max(7200, settings.cache_refresh_scan_seconds * 60)
        next_cache_refresh_fast_at = time.monotonic() + 5
        next_cache_refresh_medium_at = time.monotonic() + 15
        next_cache_refresh_slow_at = time.monotonic() + 30
        while not self._stopping.is_set():
            processed = False
            try:
                try:
                    processed = await asyncio.wait_for(
                        precompute_service.process_next(
                            None, run_task=self._run_task, save_failure=self._save_failure
                        ),
                        timeout=PRECOMPUTE_TASK_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        "precompute task exceeded %ss; writer session released",
                        PRECOMPUTE_TASK_TIMEOUT_SECONDS,
                    )
                async with db_manager.writer_session() as session:
                    repository = MarketRepository(session)

                    # Storage maintenance (every 900s)
                    if time.monotonic() >= next_maintenance_at:
                        from app.services.btc_derivatives.live_service import (
                            btc_derivatives_live_service,
                        )

                        await StorageMaintenanceService(
                            btc_derivatives_live_service.collector.archive
                        ).run(repository)
                        next_maintenance_at = time.monotonic() + 900

                    # 3. Periodic cache refresh — two cadences:
                    #    Short-horizon inputs: every 10 minutes by default.
                    #    4h/daily inputs: every two hours by default.
                    if automatic_legacy_refresh and time.monotonic() >= next_cache_refresh_fast_at:
                        await self._enqueue_periodic_refresh(
                            repository, _PERIODIC_REFRESH_PLAN_FAST
                        )
                        next_cache_refresh_fast_at = time.monotonic() + fast_interval
                    if (
                        automatic_legacy_refresh
                        and time.monotonic() >= next_cache_refresh_medium_at
                    ):
                        await self._enqueue_periodic_refresh(
                            repository, _PERIODIC_REFRESH_PLAN_MEDIUM
                        )
                        next_cache_refresh_medium_at = time.monotonic() + medium_interval
                    if automatic_legacy_refresh and time.monotonic() >= next_cache_refresh_slow_at:
                        await self._enqueue_periodic_refresh(
                            repository, _PERIODIC_REFRESH_PLAN_SLOW, include_global=True
                        )
                        next_cache_refresh_slow_at = time.monotonic() + slow_interval

            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover
                logger.exception("precompute worker failed: %s", exc)
            # Don't re-scan next_cache_refresh_at on error — use a shorter
            # back-off so we don't spin, but still retry within a reasonable time
            if not processed and not self._stopping.is_set():
                await precompute_service.wait_for_work(settings.precompute_worker_interval_seconds)

    async def _run_close_aligned_loop(self) -> None:
        """收盘对齐刷新：每根 K 线收盘后补一次行情，独立于任务队列。

        为什么独立成协程（2026-11-25 实测）：写在 ``_run_loop`` 里时，主循环是
        "取任务 → await 执行完 → 再检查"，一个 OKX 不可达的 research_price 任务
        （ConnectError 连续重试 + 单次 15s 超时）就能把收盘检查挡住几十分钟。
        独立 task 才能保证节拍。
        """
        fired: set[tuple[str, str, int]] = set()
        pending = set()
        cold_start = True
        logger.warning(
            "close_aligned_refresh: loop armed interval=%ss window=%ss",
            CLOSE_ALIGNED_CHECK_SECONDS,
            CLOSE_ALIGNED_WINDOW_SECONDS,
        )
        while not self._stopping.is_set():
            try:
                async with db_manager.session() as read_session:
                    await self._enqueue_close_aligned_refresh(
                        MarketRepository(read_session),
                        fired=fired,
                        cold_start=cold_start,
                        pending=pending,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("close_aligned_refresh: iteration failed")
                cold_start = True
            else:
                cold_start = False
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=CLOSE_ALIGNED_CHECK_SECONDS)
            except TimeoutError:
                pass

    async def _run_scan_loop(self) -> None:
        """Publish the scan independently of page requests and the task queue."""
        interval = min(30, settings.cache_refresh_scan_seconds)
        while not self._stopping.is_set():
            try:
                await self._refresh_scan_cache()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("scan_refresh: publisher failed")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=interval)
            except TimeoutError:
                pass

    async def _refresh_scan_cache(self) -> None:
        """Project published unified snapshots, then atomically publish one row."""
        from app.services.cache_registry import (
            CACHE_SOURCE_VERSION,
            cache_status,
            expires_at_for_scan,
            strategy_scan_cache_key,
        )
        from app.services.strategy_unified.opportunity_scanner import (
            SCAN_INSTRUMENT_IDS,
            OpportunityScanner,
            scan_inputs_newer_than_scan,
        )

        cache_key = strategy_scan_cache_key()
        async with db_manager.session() as session:
            repository = MarketRepository(session)
            cache = await repository.get_page_snapshot_cache(cache_key)
            status = cache_status(cache) if cache else "missing"
            if status == "fresh" and not await scan_inputs_newer_than_scan(repository, cache):
                return
            instruments = await repository.list_instruments()
            instrument_ids = [
                i.instrument_id for i in instruments if i.instrument_id in SCAN_INSTRUMENT_IDS
            ]
            if not instrument_ids:
                return
            instrument_codes = {}
            for i in instruments:
                code = getattr(i, "base_ccy", None) or getattr(i, "symbol", None) or i.instrument_id
                instrument_codes[i.instrument_id] = code

            result = await OpportunityScanner(repository).scan_published(
                instrument_ids, instrument_codes
            )

        import dataclasses
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        # PERF-P0b: 全矩阵 dataclass→dict 展开是纯 CPU 段（15 格 × 全字段），
        # 让出事件循环，避免后台发布把页面请求拖住。
        result_dict = await asyncio.to_thread(dataclasses.asdict, result)
        result_dict["cache_meta"]["source"] = "background_publisher"
        expiry = expires_at_for_scan(now)
        result_dict["cache_meta"]["fresh_until"] = expiry.isoformat()
        input_at = result.cache_meta.get("input_snapshot_at")
        input_ts = datetime.fromisoformat(input_at) if input_at else None
        async with db_manager.writer_session() as session:
            repository = MarketRepository(session)
            await repository.upsert_page_snapshot_cache(
                cache_key=cache_key,
                page_type="strategy_scan",
                payload_json=result_dict,
                status="ready",
                cache_state="fresh",
                snapshot_at=now,
                data_ts=input_ts,
                expires_at=expiry,
                source_version=CACHE_SOURCE_VERSION,
            )
        logger.info(
            "scan_refresh: published %d instruments and %d cells from snapshots",
            len(instrument_ids),
            len(result.matrix),
        )

    async def _enqueue_periodic_refresh(
        self,
        repository: MarketRepository,
        plan: tuple[tuple[str, list[str], tuple[str, ...]], ...],
        *,
        include_global: bool = False,
    ) -> None:
        """Enqueue low-priority refresh hints for all instruments."""
        try:
            instruments = await repository.list_instruments()
        except Exception:
            logger.exception("periodic_cache_refresh: list_instruments failed")
            return

        instrument_ids = [
            i.instrument_id
            for i in instruments
            if i.instrument_id
            and i.instrument_id not in RETIRED_CRYPTO_INSTRUMENT_IDS
            and i.instrument_id not in US_STOCK_IDS
        ]
        if not instrument_ids:
            return

        count = 0
        for iid in instrument_ids:
            for page, candidates, timeframes in plan:
                for tf in timeframes:
                    await precompute_service.enqueue_hint(
                        PrecomputeHintRequest(
                            current_page=page,
                            instrument_id=iid,
                            timeframe=tf,
                            reason="periodic_cache_refresh",
                            visible=False,
                            candidates=list(candidates),
                            priority=6,  # below startup(3) and user(5)
                        )
                    )
                    count += 1
        if include_global:
            for page, candidate in (("macro", "macro"), ("events", "events")):
                await precompute_service.enqueue_hint(
                    PrecomputeHintRequest(
                        current_page=page,
                        reason="periodic_cache_refresh",
                        visible=False,
                        candidates=[candidate],
                        priority=6,
                    )
                )
                count += 1
        # BTC derivatives (instrument-agnostic, refresh once per cycle)
        await precompute_service.enqueue_hint(
            PrecomputeHintRequest(
                current_page="btc-derivatives",
                reason="periodic_cache_refresh",
                visible=False,
                candidates=["btc_derivatives"],
                priority=6,
            )
        )
        count += 1
        logger.debug(
            "periodic_cache_refresh: enqueued %d hints for %d instruments",
            count,
            len(instrument_ids),
        )

    async def _enqueue_close_aligned_refresh(
        self,
        repository: MarketRepository,
        *,
        fired: set[tuple[str, str, int]],
        cold_start: bool = False,
        pending: set[tuple[str, str, int]] | None = None,
    ) -> set[tuple[str, str, int]]:
        """在收盘窗口或启动时检查已覆盖的序列；源滞后的目标保留到下轮。"""
        now_ms = int(time.time() * 1000)
        if pending is None:
            pending = set()
        catalog = [
            item
            for item in await repository.list_instruments()
            if item.instrument_id not in RETIRED_CRYPTO_INSTRUMENT_IDS
        ]
        ids = {item.instrument_id for item in catalog}
        okx = {item.instrument_id for item in catalog if is_okx_spot(item)}
        c = MarketCandle
        anchors = select(c.instrument_id, c.timeframe, func.max(c.ts_open)).group_by(
            c.instrument_id, c.timeframe
        )
        stmt = anchors.where(c.instrument_id.in_(ids), c.timeframe.in_(CLOSE_ALIGNED_TIMEFRAMES))
        if okx:
            # Only schedule calendars actually present in the archive. Native
            # 1D and workspace 1Dutc share a source and must each keep an anchor.
            daily = and_(c.instrument_id.in_(okx), c.timeframe == "1d")
            days = anchors.where(
                daily, c.source == "okx:history-candles", okx_daily_open(c.ts_open)
            ).group_by(func.extract("hour", c.ts_open))
            stmt = stmt.where(~daily).union_all(days)
        series = (await repository.session.execute(stmt)).all()
        current = set()
        retry_series = {_retry_series(*key) for key in pending}
        for iid, tf, latest in series:
            anchor = _utc_ms(latest)
            target = last_closed_bar_open_ms(tf, now_ms=now_ms, anchor_ms=anchor)
            key = (iid, tf, target)
            current.add(key)
            if key in fired:
                continue
            if not (
                cold_start
                or _retry_series(*key) in retry_series
                or close_aligned_due(tf, now_ms=now_ms, anchor_ms=anchor)
            ):
                continue
            source = "okx:history-candles" if iid in okx and tf == "1d" else None
            if await _confirmed_close(repository.session, iid, tf, target, now_ms, source=source):
                fired.add(key)
                pending.discard(key)
                continue
            pending.add(key)
            try:
                confirmed = await self._refresh_one_close_aligned(
                    instrument_id=iid, timeframe=tf, target=target
                )
            except Exception:
                logger.exception("close_aligned_refresh: failed %s %s open_ms=%d", iid, tf, target)
                continue
            if confirmed:
                pending.discard(key)
                fired.add(key)
                logger.warning("close_aligned_refresh: confirmed %s %s open_ms=%d", iid, tf, target)
            else:
                logger.warning(
                    "close_aligned_refresh: waiting for %s %s open_ms=%d", iid, tf, target
                )
        fired.intersection_update(current)
        pending.intersection_update(current)
        return fired

    async def _refresh_one_close_aligned(
        self,
        *,
        instrument_id: str,
        timeframe: str,
        target: int,
    ) -> bool:
        """直接刷新一个 (标的, 周期) 的归档，不走任务队列。

        两步与既有刷新链同口径（AGENTS §九.4 的写边界）：

        1. ``prepare_candle_refresh`` 在**独立读 session**里取源，网络请求不占写锁；
        2. 在**独立 writer session**里写库，确认时钟由归档自己的规则落盘。
        """
        from app.services.market_candle_refresh import apply_candle_refresh

        async with db_manager.session() as read_session:
            prepared = await prepare_candle_refresh(
                MarketRepository(read_session),
                instrument_id,
                timeframe,
                240,
                utc_daily=timeframe == "1d" and target % 86_400_000 == 0,
            )
        async with db_manager.writer_session() as write_session:
            await apply_candle_refresh(MarketRepository(write_session), prepared)

        async with db_manager.session() as session:
            return await _confirmed_close(
                session,
                instrument_id,
                timeframe,
                target,
                int(time.time() * 1000),
                source=prepared.candles[0].source,
            )


precompute_worker = PrecomputeWorker()
