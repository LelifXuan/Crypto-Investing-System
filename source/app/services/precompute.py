from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.core.config import settings
from app.repositories.market_repository import MarketRepository
from app.schemas.market import (
    MacroEventCalendarRead,
    MarketEventRead,
    PrecomputeHintRequest,
    PrecomputeHintResponse,
    PrecomputeStatusRead,
    PrecomputeTaskRead,
)
from app.services.alerts_bundle import AlertsBundleService
from app.services.analysis_bundle import (
    AnalysisBundleService,
    PreparedAnalysisInputs,
    analysis_publication_key,
    limit_for_view_window,
)
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    alerts_bundle_cache_key,
    expires_at_for_page,
    macro_calendar_cache_key,
    macro_overview_cache_key,
    market_context_cache_key,
    market_events_cache_key,
    monitoring_dashboard_cache_key,
    strategy_bundle_cache_key,
    strategy_unified_cache_key,
    structure_bundle_cache_key,
)
from app.services.market_candle_refresh import PreparedCandleRefresh
from app.services.monitoring_dashboard import MonitoringDashboardService
from app.services.us_stock_references import US_STOCK_IDS

UTC = timezone.utc
logger = logging.getLogger(__name__)
MAX_RECENT_TASK_RESULTS = 1000

PRIORITY_WEIGHTS = {
    "base_P0": 1000,
    "base_P1": 800,
    "base_P2": 600,
    "base_P3": 350,
    "base_P4": 120,
    "user_action_boost": 300,
    "current_page_boost": 120,
    "same_instrument_boost": 80,
    "adjacent_timeframe_boost": 40,
    "stale_boost": 60,
    "recency_boost": 20,
    "network_penalty": 80,
    "heavy_compute_penalty": 100,
    "retry_penalty_per_attempt": 60,
}

PAGE_PRIORITY_MATRIX = {
    "analysis": {
        "current": [("analysis", "P1")],
        "secondary": [("secondary_indicators", "P2")],
        "related": [("structure", "P3"), ("alerts", "P3"), ("adjacent_timeframe_analysis", "P3")],
    },
    "structure": {
        "current": [("structure", "P1")],
        "secondary": [("structure_diagnostics", "P2")],
        "related": [("alerts", "P3"), ("analysis", "P3")],
    },
    "alerts": {
        "current": [("alerts", "P1")],
        "secondary": [("microstructure", "P2"), ("divergence", "P2")],
        "related": [("structure", "P3"), ("analysis", "P3"), ("monitoring", "P3")],
    },
    "monitoring": {
        "current": [("monitoring", "P1")],
        "secondary": [("macro", "P2")],
        "related": [("analysis", "P3"), ("alerts", "P3")],
    },
    "macro": {"current": [("macro", "P2")], "secondary": [], "related": []},
    "events": {"current": [("events", "P2")], "secondary": [], "related": []},
    "knowledge": {"current": [], "secondary": [], "related": []},
    "strategy": {
        "current": [("strategy_unified", "P1"), ("strategy", "P2")],
        "secondary": [("market_context", "P2")],
        "related": [
            ("analysis", "P3"),
            ("structure", "P3"),
            ("monitoring", "P3"),
            ("macro", "P3"),
            ("btc_derivatives", "P3"),
            ("alerts", "P4"),
        ],
    },
    "btc-derivatives": {
        "current": [("btc_derivatives", "P1")],
        "secondary": [],
        "related": [],
    },
    # 2026-10-11（黄金指引批）：此前矩阵缺 gold-allocation 条目，黄金页
    # refreshGoldCore 发出的 hint（candidates=["analysis"]）被 build_tasks
    # 静默跳过（status=skipped）——冷缓存下「刷新 XAUT」永远抓不到日线，
    # workbench 首次冷启动无数据可渲染。analysis 任务经
    # AnalysisBundleService.refresh_bundle 拉取 XAUT 日线并建指标缓存。
    "gold-allocation": {
        "current": [("analysis", "P1")],
        "secondary": [],
        "related": [],
    },
}

LANE_BY_TASK = {
    "analysis": "interactive_compute",
    "secondary_indicators": "interactive_compute",
    "structure": "background_precompute",
    "structure_diagnostics": "background_precompute",
    "alerts": "background_precompute",
    "divergence": "background_precompute",
    "microstructure": "network_limited",
    "monitoring": "background_precompute",
    "macro": "maintenance",
    "events": "maintenance",
    "adjacent_timeframe_analysis": "background_precompute",
    "strategy": "background_precompute",
    "strategy_unified": "background_precompute",
    "market_context": "background_precompute",
    "btc_derivatives": "network_limited",
}

TASK_COST_CLASS = {
    "analysis": "medium",
    "secondary_indicators": "light",
    "structure": "heavy",
    "structure_diagnostics": "heavy",
    "alerts": "medium",
    "divergence": "medium",
    "microstructure": "network",
    "monitoring": "medium",
    "macro": "network",
    "events": "network",
    "adjacent_timeframe_analysis": "medium",
    "strategy": "medium",
    "strategy_unified": "heavy",
    "market_context": "light",
    "btc_derivatives": "network",
}


@dataclass(slots=True)
class PrecomputeTask:
    task_type: str
    page_type: str
    cache_key: str
    dedupe_key: str
    lane: str
    priority_level: str
    score: int
    instrument_id: str | None = None
    timeframe: str | None = None
    view_window: str | None = None
    current_page: str | None = None
    reason: str | None = None
    visible: bool = True
    attempt_count: int = 0
    created_at: float = field(default_factory=time.monotonic)
    params_hash: str = ""
    _idle_cache_hit: bool = field(default=False, init=False, repr=False)
    reused_chart_inputs: bool = field(default=False, init=False, repr=False)

    @property
    def automatic_chart_read(self) -> bool:
        if self.task_type == "analysis":
            return self.reason in {"analysis_bundle_read_refresh", "analysis_bundle_read"}
        if self.task_type == "structure":
            # Parent charts reuse only their own timeframe, under the same
            # freshness and history checks as a foreground chart.
            return self.reason in {
                "structure_bundle_read",
                "structure_cold_read",
                "structure_larger_timeframe",
            }
        return False

    @property
    def manual_chart_refresh(self) -> bool:
        return self.task_type in {"analysis", "structure"} and self.reason in {
            "analysis_manual_reload",
            "structure_manual_refresh",
            "structure_refresh",
        }

    @property
    def idle_analysis(self) -> bool:
        return (
            self.task_type == "analysis"
            and not self.visible
            and self.reason == "analysis_matrix_idle_warmup"
        )

    @property
    def reuse_fresh_analysis(self) -> bool:
        return self.idle_analysis or self.reason in {
            "startup_critical_snapshot",
            "daily_first_page_access",
        }

    def can_skip_analysis_refresh(self, bundle: Any) -> bool:
        # A visible reload may have joined while the read was in flight.
        if not self.reuse_fresh_analysis:
            return False
        if bundle.cache_state != "fresh" or bundle.freshness_state != "fresh":
            return False
        self._idle_cache_hit = self.idle_analysis
        return True

    def as_status_dict(self) -> dict:
        payload = asdict(self)
        payload.pop("_idle_cache_hit")
        payload.pop("reused_chart_inputs")
        payload["created_at"] = round(self.created_at, 3)
        return payload


class PrecomputeTaskPlanner:
    def build_tasks(self, payload: PrecomputeHintRequest) -> list[PrecomputeTask]:
        page = normalize_page(payload.current_page)
        if page not in PAGE_PRIORITY_MATRIX:
            return []
        instrument_id = payload.instrument_id or "btc-usdt-perp"
        reference_only = instrument_id.strip().lower() in US_STOCK_IDS
        if reference_only:
            if page not in {"analysis", "structure"}:
                return []
            instrument_id = instrument_id.strip().lower()
        timeframe = normalize_timeframe(payload.timeframe)
        view_window = payload.view_window or "default"
        selected_candidates = set(payload.candidates or [])
        page_plan = PAGE_PRIORITY_MATRIX[page]
        targeted = payload.reason in {
            "periodic_cache_refresh",
            "bundle_shape_guard",
            "strategy_bundle_published",
            "startup_strategy_snapshot_finalize",
        } or (payload.reason or "").startswith("strategy_cache_")
        tasks: list[PrecomputeTask] = []
        for bucket in ("current", "secondary", "related"):
            for task_type, priority_level in page_plan[bucket]:
                if targeted and selected_candidates and task_type not in selected_candidates:
                    continue
                if (
                    selected_candidates
                    and task_type not in selected_candidates
                    and bucket != "current"
                ):
                    continue
                tasks.extend(
                    self._expand_task_type(
                        task_type=task_type,
                        priority_level=priority_level,
                        page=page,
                        instrument_id=instrument_id,
                        timeframe=timeframe,
                        view_window=view_window,
                        reason=payload.reason,
                        visible=payload.visible,
                    )
                )
        direct_candidates = {
            "monitoring": "monitoring",
            "macro": "macro",
            "macro-overview": "macro",
            "macro_overview": "macro",
            "btc-derivatives": "btc_derivatives",
            "btc_derivatives": "btc_derivatives",
            "market-context": "market_context",
            "market_context": "market_context",
            "strategy": "strategy",
            "strategy-unified": "strategy_unified",
            "strategy_unified": "strategy_unified",
        }
        planned_types = {task.task_type for task in tasks}
        for raw_candidate in selected_candidates:
            task_type = direct_candidates.get(str(raw_candidate).strip().lower())
            if task_type is None or task_type in planned_types:
                continue
            expanded = self._expand_task_type(
                task_type=task_type,
                priority_level="P2",
                page=page,
                instrument_id=instrument_id,
                timeframe=timeframe,
                view_window=view_window,
                reason=payload.reason,
                visible=payload.visible,
            )
            tasks.extend(expanded)
            planned_types.update(task.task_type for task in expanded)
        if reference_only:
            # Both default related hints and explicit candidates can fan out
            # to alerts, unified strategy or market-wide context.
            tasks = [task for task in tasks if task.page_type in {"analysis", "structure"}]
        # Public hint priorities are intentionally constrained to 1..9, with
        # smaller numbers meaning more urgent work. Fold that signal into the
        # existing page/task score so a visible or manually refreshed target
        # can promote an already queued low-priority matrix warmup entry.
        request_priority = max(1, min(9, int(payload.priority)))
        request_priority_boost = (10 - request_priority) * 40
        for task in tasks:
            task.score += request_priority_boost
        return self.sort_tasks(tasks)

    def sort_tasks(self, tasks: Iterable[PrecomputeTask]) -> list[PrecomputeTask]:
        return sorted(tasks, key=lambda item: (-item.score, item.created_at))

    def _expand_task_type(
        self,
        *,
        task_type: str,
        priority_level: str,
        page: str,
        instrument_id: str,
        timeframe: str,
        view_window: str,
        reason: str | None,
        visible: bool,
    ) -> list[PrecomputeTask]:
        items: list[PrecomputeTask] = []
        if task_type == "analysis":
            limit = limit_for_view_window(timeframe, view_window)
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type="analysis",
                    cache_key=analysis_publication_key(instrument_id, timeframe, limit),
                    instrument_id=instrument_id,
                    timeframe=timeframe,
                    view_window=view_window,
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        elif task_type == "adjacent_timeframe_analysis":
            for neighbor in adjacent_timeframes(timeframe):
                limit = limit_for_view_window(neighbor, view_window)
                items.append(
                    self._build_task(
                        task_type=task_type,
                        page_type="analysis",
                        cache_key=analysis_publication_key(instrument_id, neighbor, limit),
                        instrument_id=instrument_id,
                        timeframe=neighbor,
                        view_window=view_window,
                        priority_level=priority_level,
                        page=page,
                        reason=reason,
                        visible=False,
                    )
                )
        elif task_type in {"structure", "structure_diagnostics"}:
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type="structure",
                    cache_key=structure_bundle_cache_key(instrument_id, timeframe, True, 220),
                    instrument_id=instrument_id,
                    timeframe=timeframe,
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        elif task_type == "alerts":
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type="alerts",
                    cache_key=alerts_bundle_cache_key(instrument_id, timeframe),
                    instrument_id=instrument_id,
                    timeframe=timeframe,
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        elif task_type == "monitoring":
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type="monitoring",
                    cache_key=monitoring_dashboard_cache_key(instrument_id, timeframe),
                    instrument_id=instrument_id,
                    timeframe=timeframe,
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        elif task_type == "strategy":
            for target_timeframe in strategy_stack_timeframes(page, timeframe):
                items.append(
                    self._build_task(
                        task_type=task_type,
                        page_type="strategy",
                        cache_key=strategy_bundle_cache_key(instrument_id, target_timeframe),
                        instrument_id=instrument_id,
                        timeframe=target_timeframe,
                        priority_level=priority_level,
                        page=page,
                        reason=reason,
                        visible=visible and target_timeframe == timeframe,
                    )
                )
        elif task_type == "strategy_unified":
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type="strategy_unified",
                    cache_key=strategy_unified_cache_key(instrument_id),
                    instrument_id=instrument_id,
                    timeframe="1d",
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        elif task_type == "macro":
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type="macro",
                    cache_key=macro_calendar_cache_key(200, None, None),
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        elif task_type == "events":
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type="events",
                    cache_key=market_events_cache_key(60, False),
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        elif task_type == "market_context":
            for target_timeframe in strategy_stack_timeframes(page, timeframe):
                items.append(
                    self._build_task(
                        task_type=task_type,
                        page_type="market_context",
                        cache_key=market_context_cache_key(instrument_id, target_timeframe),
                        instrument_id=instrument_id,
                        timeframe=target_timeframe,
                        priority_level=priority_level,
                        page=page,
                        reason=reason,
                        visible=visible and target_timeframe == timeframe,
                    )
                )
        elif task_type == "btc_derivatives":
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type="btc_derivatives",
                    cache_key=f"btc_derivatives:dashboard:{CACHE_SOURCE_VERSION}",
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        elif task_type in {"secondary_indicators", "microstructure", "divergence"}:
            # tracked in queue/status but executed as part of page bundle generation
            items.append(
                self._build_task(
                    task_type=task_type,
                    page_type=page if page in {"analysis", "alerts"} else "analysis",
                    cache_key=f"{task_type}:{instrument_id}:{timeframe}:{CACHE_SOURCE_VERSION}",
                    instrument_id=instrument_id,
                    timeframe=timeframe,
                    priority_level=priority_level,
                    page=page,
                    reason=reason,
                    visible=visible,
                )
            )
        return items

    def _build_task(
        self,
        *,
        task_type: str,
        page_type: str,
        cache_key: str,
        priority_level: str,
        page: str,
        reason: str | None,
        visible: bool,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        view_window: str | None = None,
    ) -> PrecomputeTask:
        dedupe_task_type = {
            "secondary_indicators": "analysis",
            "structure_diagnostics": "structure",
            "divergence": "alerts",
            "microstructure": "alerts",
            "market_context": "market_context",
            "strategy_unified": "strategy_unified",
        }.get(task_type, task_type)
        signature = (
            f"{dedupe_task_type}|{instrument_id or '-'}|{timeframe or '-'}|"
            f"{view_window or '-'}|{cache_key}"
        )
        params_hash = hashlib.sha1(signature.encode("utf-8")).hexdigest()[:12]
        dedupe_key = f"{dedupe_task_type}:{instrument_id or '-'}:{timeframe or '-'}:{params_hash}"
        lane = LANE_BY_TASK.get(task_type, "background_precompute")
        score = self._score(
            priority_level=priority_level,
            task_type=task_type,
            page=page,
            instrument_id=instrument_id,
            timeframe=timeframe,
            visible=visible,
            reason=reason,
        )
        return PrecomputeTask(
            task_type=task_type,
            page_type=page_type,
            cache_key=cache_key,
            dedupe_key=dedupe_key,
            lane=lane,
            priority_level=priority_level,
            score=score,
            instrument_id=instrument_id,
            timeframe=timeframe,
            view_window=view_window,
            current_page=page,
            reason=reason,
            visible=visible,
            params_hash=params_hash,
        )

    def _score(
        self,
        *,
        priority_level: str,
        task_type: str,
        page: str,
        instrument_id: str | None,
        timeframe: str | None,
        visible: bool,
        reason: str | None,
    ) -> int:
        score = PRIORITY_WEIGHTS[f"base_{priority_level}"]
        if visible:
            score += PRIORITY_WEIGHTS["current_page_boost"]
        if reason and any(token in reason.lower() for token in ("refresh", "manual", "click")):
            score += PRIORITY_WEIGHTS["user_action_boost"]
        if reason in {"startup_critical_snapshot", "daily_first_page_access"}:
            score -= 180
        if task_type == "strategy_unified" and reason in {
            "startup_critical_snapshot",
            "daily_first_page_access",
            "strategy_cold_start",
            "strategy_unified_cold_read",
            "strategy_unified_stale_read",
            "startup_strategy_snapshot_finalize",
        }:
            score += 360
        if instrument_id:
            score += PRIORITY_WEIGHTS["same_instrument_boost"]
        if timeframe in {"4h", "1d", "1w"} and task_type == "adjacent_timeframe_analysis":
            score += PRIORITY_WEIGHTS["adjacent_timeframe_boost"]
        if TASK_COST_CLASS.get(task_type) == "heavy":
            score -= PRIORITY_WEIGHTS["heavy_compute_penalty"]
        if TASK_COST_CLASS.get(task_type) == "network":
            score -= PRIORITY_WEIGHTS["network_penalty"]
        return score


def normalize_page(page: str) -> str:
    normalized = str(page or "").strip().lower()
    mapping = {
        "market-analysis": "analysis",
        "analysis": "analysis",
        "market-structure": "structure",
        "structure": "structure",
        "alert-center": "alerts",
        "alerts": "alerts",
        "monitoring-overview": "monitoring",
        "monitoring": "monitoring",
        "macro-calendar": "macro",
        "macro": "macro",
        "market-events": "events",
        "events": "events",
        "knowledge-base": "knowledge",
        "knowledge": "knowledge",
        "ai-strategy": "strategy",
        "strategy": "strategy",
    }
    return mapping.get(normalized, normalized)


def normalize_timeframe(timeframe: str | None) -> str:
    if timeframe == "1M":
        return "30d"
    return timeframe or "1d"


def adjacent_timeframes(timeframe: str) -> list[str]:
    ordered = ["1h", "4h", "1d", "1w", "30d"]
    if timeframe not in ordered:
        return []
    idx = ordered.index(timeframe)
    neighbors = []
    if idx - 1 >= 0:
        neighbors.append(ordered[idx - 1])
    if idx + 1 < len(ordered):
        neighbors.append(ordered[idx + 1])
    return neighbors


def strategy_stack_timeframes(page: str, timeframe: str) -> list[str]:
    if page == "strategy":
        # Queue arithmetic (2026-09-23): "strategy" bundles fan out to the
        # full six-timeframe stack per hint. The unified synthesis only reads
        # the timeframe the caller asked for (UnifiedDataLoader loads all six
        # horizons but each bundle read is cache-first and cheap when fresh),
        # so refresh only the requested timeframe here. The periodic worker
        # already walks every timeframe explicitly via its FAST/SLOW plans.
        return [timeframe]
    return [timeframe]


class PrecomputeService:
    def __init__(self) -> None:
        self._queue: list[PrecomputeTask] = []
        self._queued: dict[str, PrecomputeTask] = {}
        self._running_by_key: dict[str, PrecomputeTask] = {}
        self._last_seen_at: dict[str, float] = {}
        self._recent_failures: list[dict] = []
        self._recent_results: list[dict] = []
        self._lock = asyncio.Lock()
        self._completion_events: dict[str, asyncio.Event] = {}
        self._wakeup = asyncio.Event()
        self._visible_chart = asyncio.Event()
        self._structure_pair: tuple[PrecomputeTask, PrecomputeTask, asyncio.Event] | None = None
        self._planner = PrecomputeTaskPlanner()

    async def enqueue_hint(self, payload: PrecomputeHintRequest) -> PrecomputeHintResponse:
        if not settings.precompute_enabled:
            return PrecomputeHintResponse(status="disabled", queue_depth=len(self._queue))
        tasks = self._planner.build_tasks(payload)
        if not tasks:
            return PrecomputeHintResponse(status="skipped", queue_depth=len(self._queue))
        accepted = 0
        deduped = 0
        queued_keys: list[str] = []
        async with self._lock:
            for task in tasks:
                state = self._enqueue_task_locked(task)
                if state == "accepted":
                    accepted += 1
                elif state == "deduped":
                    deduped += 1
                # A deduped task is still a tracked active/recent job from the
                # caller's perspective. Returning its stable key lets the
                # browser poll and re-read the published snapshot instead of
                # getting stuck on a warming shell.
                if state in {"accepted", "deduped"} and task.cache_key not in queued_keys:
                    queued_keys.append(task.cache_key)
            queue_depth = len(self._queue)
            # An already queued warmup can become the visible selection.
            if payload.visible and self._running_by_key:
                self._visible_chart.set()
        if accepted:
            self._wakeup.set()
            return PrecomputeHintResponse(
                status="accepted",
                accepted=accepted,
                queued=accepted,
                deduped=deduped,
                queue_depth=queue_depth,
                queued_keys=queued_keys,
            )
        return PrecomputeHintResponse(
            status="deduped",
            accepted=0,
            queued=0,
            deduped=deduped,
            queue_depth=queue_depth,
            queued_keys=queued_keys,
        )

    async def status(self) -> PrecomputeStatusRead:
        async with self._lock:
            running_task = next(iter(self._running_by_key.values()), None)
            lane_counters: dict[str, int] = {}
            for task in self._queue:
                lane_counters[task.lane] = lane_counters.get(task.lane, 0) + 1
            return PrecomputeStatusRead(
                queue_depth=len(self._queue),
                running_task=running_task.as_status_dict() if running_task else None,
                lane_counters=lane_counters,
                recent_failures=list(self._recent_failures[-10:]),
            )

    def _active_task_locked(self, task_key: str) -> tuple[PrecomputeTask, str] | None:
        for status, tasks in (("queued", self._queue), ("running", self._running_by_key.values())):
            for task in tasks:
                if task_key in (task.dedupe_key, task.cache_key):
                    return task, status
        return None

    async def task_status(self, task_key: str, *, wait_ms: int = 0) -> PrecomputeTaskRead:
        # Subscribe under the same lock as completion, then release it before
        # waiting. Unknown keys and terminal results never allocate events.
        if wait_ms > 0:
            async with self._lock:
                active = self._active_task_locked(task_key)
                if active:
                    done = self._completion_events.setdefault(active[0].dedupe_key, asyncio.Event())
            if active:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(done.wait(), timeout=min(wait_ms, 1500) / 1000)

        # A wakeup is not proof of publication. Return the current state, even
        # if a newer job for the same key has already been queued.
        async with self._lock:
            active = self._active_task_locked(task_key)
            if active:
                task, status = active
                return PrecomputeTaskRead(
                    task_key=task_key,
                    status=status,
                    lane=task.lane,
                    priority_level=task.priority_level,
                    score=task.score,
                    cache_key=task.cache_key,
                    task_type=task.task_type,
                    instrument_id=task.instrument_id,
                    timeframe=task.timeframe,
                    reason=task.reason,
                    visible=task.visible,
                    current_page=task.current_page,
                )
            result = next(
                (
                    item
                    for item in reversed(self._recent_results)
                    if item.get("cache_key") == task_key or item.get("task_key") == task_key
                ),
                None,
            )
            if result:
                return PrecomputeTaskRead(
                    task_key=task_key,
                    status=result["status"],
                    lane=result.get("lane"),
                    cache_key=result.get("cache_key"),
                    task_type=result.get("task_type"),
                    last_error=result.get("error"),
                )
        return PrecomputeTaskRead(task_key=task_key, status="missing")

    def _remember_result(self, task: PrecomputeTask, status: str, error: str | None = None) -> None:
        # Called with the queue lock held; the bounded record distinguishes a
        # completed task from an unknown key or a lost in-memory task.
        result = {
            "task_key": task.dedupe_key,
            "cache_key": task.cache_key,
            "task_type": task.task_type,
            "lane": task.lane,
            "status": status,
            "error": error,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        self._recent_results.append(result)
        del self._recent_results[:-MAX_RECENT_TASK_RESULTS]
        if status == "error":
            self._recent_failures.append(result)
            del self._recent_failures[:-MAX_RECENT_TASK_RESULTS]

    @staticmethod
    def _selected_stock_chart(task: PrecomputeTask) -> bool:
        return (
            task.visible
            and task.task_type == "structure"
            and task.instrument_id in US_STOCK_IDS
            and task.reason in {"structure_bundle_read", "structure_cold_read"}
        )

    def _visible_index_locked(self) -> int | None:
        # The second reader normally runs a visible chart alongside an idle matrix.
        # Different windows for the same instrument and period can still
        # write identical candle rows, even when their cache keys differ.
        if len(self._running_by_key) != 1:
            return None
        warm = next(iter(self._running_by_key.values()))
        if not warm.idle_analysis:
            if not self._queue or not self._selected_stock_chart(warm):
                return None
            from app.services.structure.higher_timeframe import NEXT_TIMEFRAME

            # Only borrow the reader for the next scheduled job. Never jump
            # over a manual refresh or speculate on another instrument.
            parent = self._queue[0]
            if (
                parent.visible
                and parent.task_type == "structure"
                and parent.reason == "structure_larger_timeframe"
                and parent.instrument_id == warm.instrument_id
                and parent.timeframe == NEXT_TIMEFRAME.get(warm.timeframe)
                and parent.timeframe
                and not parent.attempt_count
            ):
                return 0
            return None
        for index, task in enumerate(self._queue):
            if (
                task.visible
                and task.task_type in {"analysis", "structure"}
                and task.cache_key != warm.cache_key
                and (task.instrument_id, task.timeframe) != (warm.instrument_id, warm.timeframe)
            ):
                return index
        return None

    async def wait_for_selected_structure(self, task: PrecomputeTask) -> bool:
        """Called outside either DB session. A manual join may have changed the reason."""
        pair = self._structure_pair
        if not pair or pair[1] is not task:
            return False
        await pair[2].wait()
        return True

    async def wait_for_visible_chart(self) -> None:
        while True:
            async with self._lock:
                if self._visible_index_locked() is not None:
                    return
                self._visible_chart.clear()
            await self._visible_chart.wait()

    async def process_next(
        self,
        repository: MarketRepository | None,
        *,
        run_task: Callable[[PrecomputeTask], Awaitable[None]] | None = None,
        save_failure: Callable[[PrecomputeTask, str], Awaitable[None]] | None = None,
        visible_during_warmup: bool = False,
    ) -> bool:
        if not settings.precompute_enabled or not self._cpu_is_idle():
            return False
        now = time.monotonic()
        retention_seconds = settings.precompute_min_seconds_between_same_key * 2
        self._last_seen_at = {
            key: value
            for key, value in self._last_seen_at.items()
            if now - value < retention_seconds
        }
        async with self._lock:
            if not self._queue:
                return False
            if visible_during_warmup:
                index = self._visible_index_locked()
                if index is None:
                    return False
                selected = next(iter(self._running_by_key.values()))
                if not selected.idle_analysis:
                    # The worker separates acquisition from publication. Direct
                    # repository execution cannot honor this ordering.
                    if run_task is None:
                        return False
                    self._structure_pair = selected, self._queue[index], asyncio.Event()
            else:
                if self._running_by_key:
                    return False
                index = 0
            task = self._queue.pop(index)
            self._queued.pop(task.dedupe_key, None)
            self._running_by_key[task.dedupe_key] = task
            if task.idle_analysis or self._selected_stock_chart(task):
                self._visible_chart.set()
        try:
            while True:
                if run_task is None:
                    if repository is None:
                        raise ValueError("precompute_repository_required")
                    await self._execute_task(repository, task)
                else:
                    await run_task(task)
                async with self._lock:
                    if task.reused_chart_inputs:
                        # A manual request can join during local calculation or
                        # commit. Keep the same tracked job until it fetches.
                        task.reused_chart_inputs = False
                        if task.manual_chart_refresh:
                            continue
                        self._last_seen_at.pop(task.dedupe_key, None)
                    if task._idle_cache_hit:
                        # Session cleanup can yield after a cache hit. A foreground
                        # request joining then still needs one real publication.
                        task._idle_cache_hit = False
                        if task.visible:
                            continue
                        # A read alone must not consume the refresh cooldown.
                        self._last_seen_at.pop(task.dedupe_key, None)
                    self._remember_result(task, "completed")
                    return True
        except asyncio.CancelledError:
            # A cancelled or timed-out task must be retryable and observable.
            async with self._lock:
                self._last_seen_at.pop(task.dedupe_key, None)
                self._remember_result(task, "error", "precompute_cancelled")
            raise
        except Exception as exc:  # pragma: no cover
            logger.exception("precompute task failed for %s: %s", task.cache_key, exc)
            if repository is not None:
                with contextlib.suppress(Exception):
                    await repository.session.rollback()
            error_text = str(exc)
            async with self._lock:
                self._remember_result(task, "error", error_text)
            if "database is locked" in error_text.lower() and task.attempt_count < 2:
                task.attempt_count += 1
                task.score -= PRIORITY_WEIGHTS["retry_penalty_per_attempt"] * task.attempt_count
                task.created_at = time.monotonic()
                async with self._lock:
                    self._queue.append(task)
                    self._queued[task.dedupe_key] = task
                    self._queue.sort(key=lambda item: (-item.score, item.created_at))
                    self._wakeup.set()
                return False
            try:
                if save_failure is not None:
                    await save_failure(task, error_text)
                elif repository is not None:
                    await self._save_failure_snapshot(repository, task, error_text)
            except Exception as write_error:
                logger.warning(
                    "precompute error-state write failed for %s: %s",
                    task.cache_key,
                    write_error,
                    exc_info=True,
                )
            return False
        finally:
            async with self._lock:
                self._running_by_key.pop(task.dedupe_key, None)
                pair = self._structure_pair
                if pair and pair[0] is task:
                    # Release this attempt even when a lock retry is requeued.
                    # Waiting for the public completion would block the retry.
                    pair[2].set()
                if pair and pair[1] is task:
                    self._structure_pair = None
                # A lock retry keeps the same key and has not finished yet.
                if task.dedupe_key not in self._queued:
                    done = self._completion_events.pop(task.dedupe_key, None)
                    if done is not None:
                        done.set()
                if self._queue:
                    self._wakeup.set()

    async def _save_failure_snapshot(
        self, repository: MarketRepository, task: PrecomputeTask, error_text: str
    ) -> None:
        existing = await repository.get_page_snapshot_cache(task.cache_key)
        if existing is not None and existing.payload_json and existing.status == "ready":
            # A failed refresh is availability evidence. Preserve the last snapshot.
            return
        now = datetime.now(timezone.utc)
        await repository.upsert_page_snapshot_cache(
            cache_key=task.cache_key,
            page_type=task.page_type,
            instrument_id=task.instrument_id,
            timeframe=task.timeframe,
            payload_json={},
            status="error",
            cache_state="error",
            snapshot_at=now,
            expires_at=expires_at_for_page(task.page_type, now, timeframe=task.timeframe),
            source_updated_at=None,
            source_version=CACHE_SOURCE_VERSION,
            last_error=error_text,
            meta_json={
                "reason": task.reason or "",
                "view_window": task.view_window,
                "lane": task.lane,
            },
        )

    async def wait_for_work(self, timeout_seconds: float) -> bool:
        async with self._lock:
            if self._queue and not self._running_by_key:
                return True
            self._wakeup.clear()
        try:
            await asyncio.wait_for(self._wakeup.wait(), timeout=timeout_seconds)
            return True
        except TimeoutError:
            return False

    def _has_new_band_history(self, task: PrecomputeTask) -> bool:
        """One completed lower-window read can justify one new parent publication."""
        if task.task_type != "structure" or task.reason != "neckline_history":
            return False
        from app.services.structure.neckline import NECKLINE_LOWER

        lower = NECKLINE_LOWER.get(task.timeframe)
        if not lower or not task.instrument_id:
            return False
        key = analysis_publication_key(task.instrument_id, lower, limit_for_view_window(lower))
        # Preserve active dedupe and the normal cooldown when the lower read
        # failed or was already available at the last parent publication.
        for row in reversed(self._recent_results):
            if row["cache_key"] == task.cache_key:
                return False
            if row["cache_key"] == key:
                return row["status"] == "completed"
        return False

    def _enqueue_task_locked(self, task: PrecomputeTask) -> str:
        now = time.monotonic()
        active = self._running_by_key.get(task.dedupe_key)
        if active is not None:
            if (active.idle_analysis and task.visible) or task.manual_chart_refresh:
                active.visible = True
                active.reason = task.reason
                active.score = max(active.score, task.score)
            return "deduped"
        existing = self._queued.get(task.dedupe_key)
        if existing is not None:
            # A speculative read must not turn a visible refresh into a
            # cache-only check or relabel a critical startup refresh.
            if existing.manual_chart_refresh or (task.idle_analysis and not existing.idle_analysis):
                return "deduped"
            existing.score = max(existing.score, task.score)
            # A higher-timeframe lookup must not relabel a queued foreground
            # request or make a scheduled acquisition eligible for local reuse.
            if task.reason and task.reason != "structure_larger_timeframe":
                existing.reason = task.reason
            if task.visible:
                existing.visible = True
            self._queue.sort(key=lambda item: (-item.score, item.created_at))
            return "deduped"
        if len(self._queue) >= settings.precompute_max_queue_size:
            return "skipped"
        last_seen = self._last_seen_at.get(task.dedupe_key, 0.0)
        # A stock 1h read started before the UTC boundary cannot confirm the
        # new close. Keep queued/running dedupe above and the full cooldown
        # for a job already admitted in this hour. Compare elapsed durations,
        # since the queue clock is monotonic and the bar clock uses UTC.
        previous_hour = (
            task.task_type == "analysis"
            and task.instrument_id in US_STOCK_IDS
            and task.timeframe == "1h"
            and task.visible
            and task.automatic_chart_read
            and now - last_seen > time.time() % 3600
        )
        bypass_recent_dedupe = (
            previous_hour
            or (
                task.task_type == "strategy_unified"
                and task.reason == "startup_strategy_snapshot_finalize"
            )
            or (
                # A malformed published row is new evidence of a failed repair.
                # Active/queued work was deduped above; a completed old task must
                # not masquerade as a fresh repair of this row.
                task.task_type == "strategy" and task.reason == "bundle_shape_guard"
            )
        )
        if (
            not bypass_recent_dedupe
            and now - last_seen < settings.precompute_min_seconds_between_same_key
            and not self._has_new_band_history(task)
        ):
            return "deduped"
        self._last_seen_at[task.dedupe_key] = now
        self._queue.append(task)
        self._queued[task.dedupe_key] = task
        self._queue.sort(key=lambda item: (-item.score, item.created_at))
        return "accepted"

    async def _execute_task(
        self,
        repository: MarketRepository | None,
        task: PrecomputeTask,
        *,
        analysis_inputs: PreparedAnalysisInputs | None = None,
        alert_inputs: PreparedCandleRefresh | None = None,
        structure_inputs: PreparedCandleRefresh | None = None,
        unified_payload: dict[str, Any] | None = None,
        macro_overview: Any | None = None,
    ) -> None:
        if task.page_type == "analysis" and task.instrument_id and task.timeframe:
            service = AnalysisBundleService(repository)
            if task.reuse_fresh_analysis:
                existing = await service.get_bundle(
                    task.instrument_id,
                    task.timeframe,
                    task.view_window or "default",
                )
                if task.can_skip_analysis_refresh(existing):
                    return
            kwargs = {"prepared_inputs": analysis_inputs} if analysis_inputs is not None else {}
            await service.refresh_bundle(
                task.instrument_id, task.timeframe, task.view_window or "default", **kwargs
            )
            return
        if task.page_type == "alerts" and task.instrument_id and task.timeframe:
            kwargs = {"prepared_inputs": alert_inputs} if alert_inputs is not None else {}
            await AlertsBundleService(repository).refresh_bundle(
                task.instrument_id, task.timeframe, **kwargs
            )
            return
        if task.page_type == "monitoring" and task.instrument_id and task.timeframe:
            await MonitoringDashboardService(repository).refresh_bundle(
                task.instrument_id,
                task.timeframe,
            )
            return
        if task.page_type == "strategy" and task.instrument_id and task.timeframe:
            from app.services.strategy_signal.service import StrategySignalService

            await StrategySignalService(repository).refresh_bundle(
                task.instrument_id,
                task.timeframe,
                reason=task.reason or "precompute",
            )
            # Re-synthesise after a source bundle is published. Keep this at
            # priority 9 so pending period bundles drain before the unified
            # snapshot reads them; the scan publisher then projects that row.
            await self.enqueue_hint(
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
            return
        if task.page_type == "strategy_unified" and task.instrument_id:
            from app.services.strategy_unified.publication import (
                ensure_degraded_does_not_replace_lkg,
            )

            # T5-residual 清偿：构建已在 worker 读 session 完成（写锁外），
            # 此处只做短 writer 发布（写锁内无网络）。直调兼容：未带 payload
            # 的旧调用走一次性构建（仅测试/兜底，生产走 worker 分支）。
            started = time.perf_counter()
            if unified_payload is None:
                from app.services.strategy_unified.unified_service import (
                    UnifiedStrategyService,
                )

                assert repository is not None
                unified_payload = await UnifiedStrategyService(repository).build_unified_strategy(
                    task.instrument_id,
                    force=task.reason != "strategy_bundle_published",
                )
            payload = unified_payload
            assert repository is not None
            await ensure_degraded_does_not_replace_lkg(repository, task.cache_key, payload)
            now = datetime.now(timezone.utc)
            await repository.upsert_page_snapshot_cache(
                cache_key=task.cache_key,
                page_type="strategy_unified",
                instrument_id=task.instrument_id,
                timeframe=None,
                payload_json=payload,
                status="ready",
                cache_state="fresh" if payload.get("status") != "degraded" else "stale",
                snapshot_at=now,
                data_ts=now,
                expires_at=expires_at_for_page("strategy_unified", now, timeframe=task.timeframe),
                source_updated_at=now,
                source_version=CACHE_SOURCE_VERSION,
                cost_ms=int((time.perf_counter() - started) * 1000),
                meta_json={"reason": task.reason or "", "lane": task.lane},
            )
            return
        if task.page_type == "structure" and task.instrument_id and task.timeframe:
            from app.services.structure import StructureSnapshotService

            service = StructureSnapshotService(repository)
            if task.reason in {"startup_critical_snapshot", "daily_first_page_access"}:
                existing = await service.get_bundle(
                    task.instrument_id,
                    task.timeframe,
                    include_geometry=True,
                    candles_limit=220,
                )
                if existing.cache_state == "fresh" and existing.freshness_state == "fresh":
                    return
            # One provider read / detector pass publishes both the requested
            # and default cache keys. refresh_snapshot + persist_bundle_cache
            # used to run the same expensive pipeline twice per task.
            kwargs = {"prepared_inputs": structure_inputs} if structure_inputs is not None else {}
            await service.persist_bundle_cache(
                task.instrument_id,
                task.timeframe,
                include_geometry=True,
                candles_limit=220,
                **kwargs,
            )
            return
        if task.page_type == "market_context" and task.instrument_id and task.timeframe:
            from app.services.market_context import MarketContextBuilder

            started = time.perf_counter()
            context = await MarketContextBuilder(repository).get_context(
                task.instrument_id,
                task.timeframe,
                cache_only=True,
            )
            now = datetime.now(timezone.utc)
            await repository.upsert_page_snapshot_cache(
                cache_key=task.cache_key,
                page_type="market_context",
                instrument_id=task.instrument_id,
                timeframe=task.timeframe,
                payload_json=context.__dict__,
                status="ready",
                cache_state=context.cache_meta.get("cache_state") or "fresh",
                snapshot_at=now,
                data_ts=now,
                expires_at=expires_at_for_page("market_context", now, timeframe=task.timeframe),
                source_updated_at=now,
                source_version=CACHE_SOURCE_VERSION,
                cost_ms=int((time.perf_counter() - started) * 1000),
                meta_json={"reason": task.reason or "", "lane": task.lane},
            )
            return
        if task.page_type == "btc_derivatives":
            from app.services.btc_derivatives.live_service import btc_derivatives_live_service

            if task.reason in {
                "startup_critical_snapshot",
                "daily_first_page_access",
            } and btc_derivatives_live_service.collector.cache.read_snapshot(
                settings.btc_derivatives_stale_max_seconds
            ):
                return
            await btc_derivatives_live_service.dashboard(force=True)
            await self.enqueue_hint(
                PrecomputeHintRequest(
                    current_page="strategy",
                    instrument_id=task.instrument_id or "btc-usdt-perp",
                    timeframe="1d",
                    reason="derivatives_snapshot_updated",
                    visible=False,
                    candidates=["strategy_unified"],
                    priority=2,
                )
            )
            return
        if task.page_type == "macro":
            items = await repository.list_macro_events(limit=200)
            payload = [
                MacroEventCalendarRead.model_validate(item).model_dump(mode="json")
                for item in items
            ]
            now = datetime.now(timezone.utc)
            await repository.upsert_page_snapshot_cache(
                cache_key=task.cache_key,
                page_type="macro",
                payload_json={"items": payload},
                status="ready",
                cache_state="fresh",
                snapshot_at=now,
                data_ts=max((item.scheduled_at for item in items), default=now),
                expires_at=expires_at_for_page("macro", now),
                source_updated_at=max((item.scheduled_at for item in items), default=now),
                source_version=CACHE_SOURCE_VERSION,
                meta_json={"lane": task.lane},
            )
            from app.services.macro_overview import MacroOverviewService

            overview_started = time.perf_counter()
            overview = macro_overview
            if overview is None:
                overview = await MacroOverviewService(repository).build_overview(now=now)
            overview_payload = overview.model_dump(mode="json")
            await repository.upsert_page_snapshot_cache(
                cache_key=macro_overview_cache_key(),
                page_type="macro",
                payload_json={"overview": overview_payload},
                status="ready",
                cache_state="fresh",
                snapshot_at=now,
                data_ts=now,
                expires_at=expires_at_for_page("macro", now),
                source_updated_at=now,
                source_version=CACHE_SOURCE_VERSION,
                cost_ms=int((time.perf_counter() - overview_started) * 1000),
                meta_json={"lane": task.lane, "kind": "macro_overview"},
            )
            return
        if task.page_type == "events":
            items = await repository.list_market_events(limit=60)
            mapping = await repository.list_market_event_instrument_ids(
                [item.event_id for item in items]
            )
            payload = [
                MarketEventRead(
                    event_id=item.event_id,
                    category=item.category,
                    title=item.title,
                    summary=item.summary,
                    source=item.source,
                    reliability=item.reliability,
                    ts_event=item.ts_event,
                    payload_json=item.payload_json,
                    instrument_ids=mapping.get(item.event_id, []),
                ).model_dump(mode="json")
                for item in items
            ]
            now = datetime.now(timezone.utc)
            await repository.upsert_page_snapshot_cache(
                cache_key=task.cache_key,
                page_type="events",
                payload_json={"items": payload},
                status="ready",
                cache_state="fresh",
                snapshot_at=now,
                data_ts=max((item.ts_event for item in items), default=now),
                expires_at=expires_at_for_page("events", now),
                source_updated_at=max((item.ts_event for item in items), default=now),
                source_version=CACHE_SOURCE_VERSION,
                meta_json={"lane": task.lane},
            )

    @staticmethod
    def _cpu_is_idle() -> bool:
        if hasattr(os, "getloadavg"):
            try:
                load = os.getloadavg()[0]
                cpu_count = os.cpu_count() or 1
                return (load / cpu_count) <= settings.precompute_cpu_idle_threshold
            except OSError:
                return True
        return True


precompute_service = PrecomputeService()
