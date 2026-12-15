from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import desc, select
from sqlalchemy.exc import SQLAlchemyError

from app.db.models.market import StrategySignal
from app.repositories.market_repository import MarketRepository
from app.schemas.market import PrecomputeHintRequest
from app.services.cache_registry import (
    CACHE_SOURCE_VERSION,
    bundle_status_message,
    cache_status,
    expires_at_for_strategy,
    source_freshness,
    strategy_bundle_cache_key,
)
from app.services.strategy_signal.confidence_dimensions import build_confidence_report
from app.services.strategy_signal.config_loader import load_strategy_signal_config
from app.services.strategy_signal.input_contract import is_usable_price
from app.services.strategy_signal.iteration_engine import IterationEngine
from app.services.strategy_signal.review_engine import ReviewEngine
from app.services.strategy_signal.rule_version import SIGNAL_MODEL_VERSION
from app.services.strategy_signal.scoring_engine import DirectionScoringEngine
from app.services.strategy_signal.setup_lifecycle import (
    ACTIVE_STATES,
    TERMINAL_STATES,
    apply_lifecycle_to_decision,
    build_frozen_setup,
    evaluate_setup_lifecycle,
)
from app.services.strategy_signal.snapshot_builder import StrategySnapshotBuilder
from app.services.strategy_signal.strategy_generator import StrategyGenerator

logger = logging.getLogger(__name__)


def _json_hash(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _jsonable(payload: dict) -> dict:
    return json.loads(json.dumps(payload, ensure_ascii=False, default=str))


def _decimal(value) -> Decimal | None:
    try:
        if value is None:
            return None
        return Decimal(str(value))
    except Exception:
        return None


def _utc_now() -> datetime:
    return datetime.now(UTC)


class StrategySignalUnavailable(RuntimeError):
    """Raised when there is no generated strategy signal to persist."""


async def apply_setup_state_update(repository: MarketRepository, setup_id: str, state: str) -> None:
    """Re-check the setup row and persist its lifecycle state on ``repository``."""
    result = await repository.session.execute(
        select(StrategySignal)
        .where(
            StrategySignal.signal_key == setup_id,
            StrategySignal.signal_type == "strategy_setup",
        )
        .order_by(desc(StrategySignal.signal_ts))
        .limit(1)
    )
    signal = result.scalar_one_or_none()
    if signal is None:
        return
    signal.signal_state = state
    metadata = dict(signal.metadata_json or {})
    setup = dict(metadata.get("setup") or {})
    setup["last_lifecycle_state"] = state
    metadata["setup"] = setup
    metadata["last_lifecycle_state"] = state
    signal.metadata_json = metadata
    await repository.session.flush()


async def apply_setup_insert(
    repository: MarketRepository, setup: dict, snapshot: dict, decision: dict, config: dict
) -> None:
    """Insert a frozen setup unless the same setup_id already exists (re-check at write time)."""
    result = await repository.session.execute(
        select(StrategySignal)
        .where(
            StrategySignal.signal_key == setup["setup_id"],
            StrategySignal.signal_type == "strategy_setup",
        )
        .limit(1)
    )
    if result.scalar_one_or_none() is not None:
        return
    signal = StrategySignal(
        signal_key=setup["setup_id"],
        recommendation_id=None,
        template_key=decision.get("pattern_type"),
        signal_type="strategy_setup",
        instrument_id=snapshot["instrument_id"],
        timeframe=snapshot["timeframe"],
        signal_ts=_utc_now(),
        direction=setup["direction"],
        signal_state=setup.get("last_lifecycle_state", "SETUP_DETECTED"),
        confidence_score=_decimal(decision.get("confidence_score")),
        entry_price=_decimal(setup.get("entry_price")),
        stop_loss_price=_decimal(setup.get("stop_price")),
        take_profit_price=_decimal(setup.get("take_profit_1")),
        risk_reward_ratio=_decimal(setup.get("rr1")),
        position_size_pct=_decimal((decision.get("primary_strategy") or {}).get("capital_pct")),
        signal_source="ai_strategy_setup_v17",
        trigger_indicators_json=decision.get("trigger_diagnostics", []),
        context_snapshot_json=_jsonable(snapshot),
        market_condition_json=_jsonable(
            {
                "state": decision.get("strategy_state"),
                "bias": decision.get("strategy_bias"),
                "scores": {
                    "long": decision.get("long_score"),
                    "short": decision.get("short_score"),
                    "neutral": decision.get("neutral_score"),
                },
            }
        ),
        metadata_json={
            "setup_version": "v1.7",
            "setup": _jsonable(setup),
            "model_version": str(
                config.get("model_versions", {}).get("strategy_model", SIGNAL_MODEL_VERSION)
            ),
            "config_version": str(
                config.get("version", "market-strategy-signal-v1.7-real-momentum-v3")
            ),
            "initial_snapshot_hash": setup.get("initial_snapshot_hash"),
        },
    )
    repository.session.add(signal)
    await repository.session.flush()


async def apply_signal_insert(
    repository: MarketRepository, row: StrategySignal, *, auto_save: bool
) -> None:
    """Insert one market strategy signal row on ``repository``.

    ``auto_save=True`` re-runs the UTC-day dedupe against the writer session so
    two recalc lanes cannot double-save the same day's signal.
    """
    if auto_save:
        from sqlalchemy import func

        # signal_ts and the stored daily boundary are UTC, not local time.
        today = _utc_now().date()
        stmt = (
            select(func.count())
            .select_from(StrategySignal)
            .where(
                StrategySignal.instrument_id == row.instrument_id,
                StrategySignal.timeframe == row.timeframe,
                StrategySignal.signal_type == "market_strategy_signal",
                func.date(StrategySignal.signal_ts) == today,
            )
        )
        result = await repository.session.execute(stmt)
        if (result.scalar() or 0) > 0:
            return
    repository.session.add(row)
    await repository.session.flush()


class StrategySignalService:
    def __init__(self, repository: MarketRepository, write_journal: Any | None = None) -> None:
        self.repository = repository
        # T5：非空时，事实写入记入 journal、由 writer 阶段串行重放；空时保持
        # 旧行为——立即写入调用方 session（precompute 兼容通道仍整体持 writer）。
        self.write_journal = write_journal

    async def get_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        enqueue_refresh: bool = True,
    ) -> dict:
        cache_key = strategy_bundle_cache_key(instrument_id, timeframe)
        cache = await self.repository.get_page_snapshot_cache(cache_key)
        status = cache_status(cache)
        if cache is not None and isinstance(cache.payload_json, dict) and cache.payload_json:
            freshness = source_freshness(cache.source_updated_at, timeframe)
            payload = dict(cache.payload_json)
            snapshot = payload.get("snapshot")
            snapshot_config = snapshot.get("config") if isinstance(snapshot, dict) else None
            model_versions = (
                snapshot_config.get("model_versions") if isinstance(snapshot_config, dict) else None
            )
            source_model = (
                model_versions.get("strategy_model") if isinstance(model_versions, dict) else None
            )
            current_model = SIGNAL_MODEL_VERSION
            old_rule = source_model != current_model
            if old_rule:
                status = "stale" if status in {"fresh", "stale"} else status
                previous = payload.get("decision")
                if isinstance(previous, dict):
                    payload["historical_decision"] = previous
                    historical = {
                        **previous,
                        "historical_strategy_state": previous.get("strategy_state"),
                        "historical_strategy_bias": previous.get("strategy_bias"),
                        "strategy_state": "HISTORICAL_RULE_SNAPSHOT",
                        "strategy_state_label": "旧规则结果，仅供回看",
                        "strategy_permission": "observe_only",
                        "strategy_permission_label": "仅供回看",
                        "next_trigger": "旧规则结果仅供回看，请等待新规则更新。",
                        "trigger_summary": "旧规则结果仅供回看。",
                        "active_setup": None,
                    }
                    for key in (
                        "primary_strategy",
                        "alternative_strategy",
                        "backup_strategy",
                        "long_plan",
                        "short_plan",
                    ):
                        plan = previous.get(key)
                        if isinstance(plan, dict):
                            historical[key] = {
                                **plan,
                                "entry_zone": [],
                                "entry_price_range": [],
                                "entry_price": None,
                                "stop_price": None,
                                "take_profit_1": None,
                                "take_profit_2": None,
                                "risk_reward_ratio": None,
                                "risk_reward_1": None,
                                "capital_pct": 0,
                                "max_leverage": 0,
                                "levels": {},
                            }
                    payload["decision"] = historical
            payload.update(
                {
                    "status": "ready" if status == "fresh" else status,
                    "cache_state": status,
                    "freshness_state": "stale_revalidating" if old_rule else freshness.state,
                    "source_age_seconds": freshness.age_seconds,
                    "refresh_enqueued": False,
                    "snapshot_at": cache.snapshot_at,
                    "data_ts": cache.data_ts,
                    "expires_at": cache.expires_at,
                    "source_version": cache.source_version or CACHE_SOURCE_VERSION,
                    "status_message": "旧规则结果仅供回看，等待按新规则更新。"
                    if old_rule
                    else bundle_status_message(status),
                    "rule_version_state": "historical" if old_rule else "current",
                }
            )
            if (
                status in {"stale", "missing", "error"} or freshness.state in {"expired", "missing"}
            ) and enqueue_refresh:
                receipt = await self.enqueue_refresh(
                    instrument_id, timeframe, reason=f"strategy_cache_{status}"
                )
                keys = receipt.get("queued_keys", []) if isinstance(receipt, dict) else []
                key = strategy_bundle_cache_key(instrument_id, timeframe)
                payload["refresh_enqueued"] = key in keys
                payload["refresh_task_key"] = key if key in keys else None
            return payload

        receipt = (
            await self.enqueue_refresh(instrument_id, timeframe, reason="strategy_cache_missing")
            if enqueue_refresh
            else None
        )
        keys = receipt.get("queued_keys", []) if isinstance(receipt, dict) else []
        key = strategy_bundle_cache_key(instrument_id, timeframe)
        return self._missing_payload(
            instrument_id,
            timeframe,
            refresh_enqueued=key in keys,
            refresh_task_key=key if key in keys else None,
        )

    def _finalize_bundle_payload(self, payload: dict, timeframe: str) -> None:
        """纯字段补齐（无写入）：worker 读会话阶段与 refresh_bundle 共用。"""
        now = _utc_now()
        payload.update(
            {
                "status": payload.get("status") or "ready",
                "cache_state": "fresh",
                "freshness_state": source_freshness(
                    payload.get("generated_at") or now,
                    timeframe,
                    now=now,
                ).state,
                "source_age_seconds": 0,
                "refreshed": True,
                "refresh_enqueued": False,
                "snapshot_at": now,
                "data_ts": payload.get("generated_at") or now,
                "expires_at": expires_at_for_strategy(timeframe, now),
                "source_version": CACHE_SOURCE_VERSION,
                "status_message": payload.get("status_message") or bundle_status_message("fresh"),
                "refresh_completed_at": now,
            }
        )

    async def _publish_bundle_payload(
        self,
        instrument_id: str,
        timeframe: str,
        payload: dict,
        *,
        reason: str,
        started: float,
    ) -> None:
        """发布已 finalize 的快照（单条 upsert，调用方负责 writer 事务边界）。"""
        now = _utc_now()
        await self.repository.upsert_page_snapshot_cache(
            cache_key=strategy_bundle_cache_key(instrument_id, timeframe),
            page_type="strategy",
            instrument_id=instrument_id,
            timeframe=timeframe,
            payload_json=_jsonable(payload),
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            data_ts=payload["data_ts"],
            expires_at=payload["expires_at"],
            source_updated_at=payload["data_ts"],
            source_version=CACHE_SOURCE_VERSION,
            cost_ms=int((time.perf_counter() - started) * 1000),
            meta_json={"reason": reason},
        )

    async def refresh_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        reason: str = "scheduled",
    ) -> dict:
        started = time.perf_counter()
        try:
            payload = await self.build_bundle_uncached(instrument_id, timeframe)
            self._finalize_bundle_payload(payload, timeframe)
            await self._publish_bundle_payload(
                instrument_id, timeframe, payload, reason=reason, started=started
            )
            self._schedule_review_refresh(instrument_id, timeframe)
            return payload
        except Exception as exc:
            if isinstance(exc, SQLAlchemyError):
                raise  # The caller owns rollback/close of the failed transaction.
            now = _utc_now()
            existing = await self.repository.get_page_snapshot_cache(
                strategy_bundle_cache_key(instrument_id, timeframe)
            )
            if existing is not None and existing.payload_json and existing.status == "ready":
                raise
            await self.repository.upsert_page_snapshot_cache(
                cache_key=strategy_bundle_cache_key(instrument_id, timeframe),
                page_type="strategy",
                instrument_id=instrument_id,
                timeframe=timeframe,
                payload_json={},
                status="error",
                cache_state="error",
                snapshot_at=now,
                expires_at=expires_at_for_strategy(timeframe, now),
                source_version=CACHE_SOURCE_VERSION,
                cost_ms=int((time.perf_counter() - started) * 1000),
                last_error=str(exc),
                meta_json={"reason": reason},
            )
            raise

    async def build_bundle_for_publish(
        self, instrument_id: str, timeframe: str
    ) -> tuple[dict, float]:
        """T5-residual 清偿：worker 读会话阶段的构建入口。

        与 :meth:`refresh_bundle` 的差异：**不发布、不写任何行**——构建期产生的
        setup/signal 事实写入已经 defer 进 ``write_journal``（构造时传入），由
        worker 的 writer 短事务 ``journal.apply`` 串行落库后调用
        :meth:`publish_prebuilt_bundle` 发布。返回 ``(payload, started)``，
        started 供 writer 阶段沿用同一 cost_ms 口径。
        """
        started = time.perf_counter()
        payload = await self.build_bundle_uncached(instrument_id, timeframe)
        self._finalize_bundle_payload(payload, timeframe)
        return payload, started

    async def publish_prebuilt_bundle(
        self,
        instrument_id: str,
        timeframe: str,
        payload: dict,
        *,
        reason: str,
        started: float,
    ) -> None:
        """writer 短事务内的发布入口（配套 :meth:`build_bundle_for_publish`）。

        只做快照 upsert + 复盘刷新调度；journal.apply 由调用方在本事务内先行
        串行落库（任一失败整批回滚，保旧快照）。
        """
        await self._publish_bundle_payload(
            instrument_id, timeframe, payload, reason=reason, started=started
        )
        self._schedule_review_refresh(instrument_id, timeframe)

    async def write_error_snapshot(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        reason: str,
        started: float,
        error: Exception,
    ) -> bool:
        """构建失败时的 error 快照（worker 短 writer 事务调用）。

        与 :meth:`refresh_bundle` 的 except 分支同语义：已有 ready LKG 时保留
        旧快照并返回 False，否则写 error 快照返回 True。SQLAlchemyError 由调用方
        自行处理（其事务已回滚，本方法不适用）。
        """
        now = _utc_now()
        existing = await self.repository.get_page_snapshot_cache(
            strategy_bundle_cache_key(instrument_id, timeframe)
        )
        if existing is not None and existing.payload_json and existing.status == "ready":
            return False
        await self.repository.upsert_page_snapshot_cache(
            cache_key=strategy_bundle_cache_key(instrument_id, timeframe),
            page_type="strategy",
            instrument_id=instrument_id,
            timeframe=timeframe,
            payload_json={},
            status="error",
            cache_state="error",
            snapshot_at=now,
            expires_at=expires_at_for_strategy(timeframe, now),
            source_version=CACHE_SOURCE_VERSION,
            cost_ms=int((time.perf_counter() - started) * 1000),
            last_error=str(error),
            meta_json={"reason": reason},
        )
        return True

    @staticmethod
    def _schedule_review_refresh(instrument_id: str, timeframe: str) -> None:
        """Dispatch the post-recalc review observation refresh (own writer tx).

        复盘观察补写是独立后台任务：失败只在复盘读接口的 warnings 里可见，
        不回滚已发布策略快照；调度失败（例如测试环境没有 job service）同样
        只记录日志。
        """
        from app.services.strategy_signal.review_refresh import ensure_review_refresh

        try:
            ensure_review_refresh(instrument_id, timeframe)
        except Exception:  # noqa: BLE001 - scheduling must never fail the lane
            logger.warning(
                "strategy_review_refresh_schedule_failed: instrument=%s timeframe=%s",
                instrument_id,
                timeframe,
                exc_info=True,
            )

    async def build_bundle_uncached(self, instrument_id: str, timeframe: str) -> dict:
        config = load_strategy_signal_config()
        versions = config.get("model_versions")
        if not isinstance(versions, dict) or versions.get("strategy_model") != SIGNAL_MODEL_VERSION:
            raise StrategySignalUnavailable("策略规则版本与配置不一致，无法生成新快照。")
        snapshot = await StrategySnapshotBuilder(
            self.repository, write_journal=self.write_journal
        ).build(
            instrument_id,
            timeframe,
            dependency_policy="cache_only",
        )
        snapshot["config"] = config
        scores = DirectionScoringEngine(config).compute(snapshot)
        confidence_report = build_confidence_report(snapshot, scores)
        decision = StrategyGenerator(config).build_decision(snapshot, scores)
        active_setup = await self._get_active_setup(
            snapshot["instrument_id"], snapshot["timeframe"]
        )
        if active_setup is not None:
            lifecycle = evaluate_setup_lifecycle(active_setup, snapshot, config)
            missing_momentum = bool(
                (snapshot.get("momentum_evidence") or {}).get("required_missing")
            )
            lifecycle_state = lifecycle.get("state")
            if missing_momentum and lifecycle_state not in TERMINAL_STATES | {"TP1_HIT"}:
                # Keep the frozen setup, but neither publish nor persist an
                # entry transition while its momentum evidence is incomplete.
                decision["active_setup"] = active_setup
                decision["setup_lifecycle"] = {
                    "state": active_setup.get("last_lifecycle_state") or "SETUP_DETECTED",
                    "state_label": "等待动量数据",
                    "reason": "动量历史不足，暂停入场信号。",
                    "is_terminal": False,
                    "paused_for_momentum": True,
                }
            else:
                decision = apply_lifecycle_to_decision(decision, active_setup, lifecycle, config)
                decision["setup_lifecycle"]["state_label"] = self._state_label(lifecycle_state)
                decision["missed_move"] = {
                    "moved_r": lifecycle.get("moved_r"),
                    "moved_atr": lifecycle.get("moved_atr"),
                    "is_missed": lifecycle_state == "MOVE_MISSED",
                }
                await self._update_setup_state(
                    active_setup["setup_id"], lifecycle_state or "SETUP_DETECTED"
                )
        else:
            candidate = await self._maybe_persist_candidate_setup(snapshot, decision, config)
            if candidate is not None:
                decision["active_setup"] = candidate
                decision["setup_lifecycle"] = {
                    "state": "SETUP_DETECTED",
                    "state_label": self._state_label("SETUP_DETECTED"),
                    "reason": "new setup created",
                    "is_terminal": False,
                }
        decision["confidence_report"] = confidence_report
        decision["confidence_buckets"] = confidence_report["confidence_buckets"]
        # T5：复盘观察（outcome/observation 行）不再嵌在策略重算的事务里同步
        # 更新。这里只读已有结果出摘要；补写由重算完成后的独立短事务（统一
        # 重建）或 ensure_review_refresh 后台任务（周期刷新）负责，且都走
        # writer 事务（「更新受 writer 事务保护」合同不变）。
        review = await ReviewEngine(self.repository).build_review(
            snapshot["instrument_id"],
            snapshot["timeframe"],
            limit=80,
            update_outcomes=False,
        )
        proposals = IterationEngine(self.repository).proposals_for_review(review)
        confidence_value = float(decision.get("confidence_score") or scores.confidence or 0.0)
        status = "ready" if confidence_value >= 70 else "low_confidence"
        status_message = (
            f"策略信号已生成，当前综合置信度 {confidence_value:.0f}/100。"
            "低置信维度已体现在仓位、入场许可和风险门禁中。"
        )
        auto_save_states = {
            "LONG_TRIGGERED",
            "SHORT_TRIGGERED",
            "WAIT_LONG_CONFIRMATION",
            "WAIT_SHORT_CONFIRMATION",
        }
        if decision.get("strategy_state", "") in auto_save_states:
            await self._auto_save(instrument_id, timeframe, snapshot, decision, config)
        return {
            "instrument_id": snapshot["instrument_id"],
            "timeframe": snapshot["timeframe"],
            "generated_at": _utc_now(),
            "current_price": snapshot.get("current_price"),
            "status": status,
            "cache_state": "fresh",
            "status_message": status_message,
            "snapshot": snapshot,
            "decision": decision,
            "review_summary": review,
            "iteration_proposals": proposals,
            "dependency_state": snapshot.get("dependency_state", {}),
        }

    async def enqueue_refresh(self, instrument_id: str, timeframe: str, *, reason: str) -> dict:
        from app.services.precompute import precompute_service

        response = await precompute_service.enqueue_hint(
            PrecomputeHintRequest(
                current_page="strategy",
                instrument_id=instrument_id,
                timeframe=timeframe,
                reason=reason,
                visible=True,
                candidates=["strategy"],
                priority=1,
            )
        )
        return response.model_dump(mode="json")

    async def _get_active_setup(self, instrument_id: str, timeframe: str) -> dict | None:
        current_model = SIGNAL_MODEL_VERSION
        stmt = (
            select(StrategySignal)
            .where(
                StrategySignal.instrument_id == instrument_id,
                StrategySignal.timeframe == timeframe,
                StrategySignal.signal_type == "strategy_setup",
                StrategySignal.metadata_json["model_version"].as_string() == current_model,
            )
            .order_by(desc(StrategySignal.signal_ts))
            .limit(20)
        )
        result = await self.repository.session.execute(stmt)
        for row in result.scalars().all():
            metadata = row.metadata_json or {}
            if metadata.get("setup_version") != "v1.7":
                continue
            # Preserve older frozen setups as historical facts; they cannot
            # silently restore trigger states produced by a different rule set.
            if metadata.get("model_version") != current_model:
                continue
            setup = metadata.get("setup")
            if not isinstance(setup, dict):
                continue
            state = str(row.signal_state or setup.get("last_lifecycle_state") or "")
            if state in TERMINAL_STATES:
                continue
            if state in ACTIVE_STATES or state in {"active", "waiting", "triggered"}:
                return setup
        return None

    async def _update_setup_state(self, setup_id: str | None, state: str) -> None:
        if not setup_id:
            return
        if self.write_journal is not None:
            self.write_journal.defer(
                "setup_state_update",
                lambda repository: apply_setup_state_update(repository, setup_id, state),
            )
            return
        await apply_setup_state_update(self.repository, setup_id, state)

    async def _maybe_persist_candidate_setup(
        self,
        snapshot: dict,
        decision: dict,
        config: dict,
    ) -> dict | None:
        side = decision.get("strategy_bias")
        if side not in {"long", "short"}:
            return None
        state = str(decision.get("strategy_state") or "")
        allowed_states = {
            "SETUP_DETECTED",
            "WAIT_LONG_CONFIRMATION",
            "WAIT_SHORT_CONFIRMATION",
            "WAIT_LOWER_TF_CONFIRMATION",
            "WAIT_PULLBACK_CONFIRMATION",
            "LONG_TRIGGERED",
            "SHORT_TRIGGERED",
            "TREND_FOLLOW_TRIGGERED",
            "BREAKDOWN_TRIGGERED",
            "BREAKOUT_TRIGGERED",
        }
        if state not in allowed_states:
            return None
        primary = decision.get("primary_strategy") or {}
        levels = primary.get("levels") or {}
        if not levels.get("is_valid"):
            return None
        valid_bars = int(
            (config.get("thresholds", {}).get("setup_valid_bars") or {}).get(
                snapshot["timeframe"], 10
            )
        )
        setup = build_frozen_setup(
            instrument_id=snapshot["instrument_id"],
            timeframe=snapshot["timeframe"],
            side=side,
            levels=levels,
            entry_mode=str(
                decision.get("entry_mode") or primary.get("entry_mode") or "pullback_confirm"
            ),
            snapshot=snapshot,
            valid_bars=valid_bars,
        )
        setup["last_lifecycle_state"] = state if state in ACTIVE_STATES else "SETUP_DETECTED"
        await self._persist_setup(setup, snapshot, decision, config)
        return setup

    async def _persist_setup(
        self, setup: dict, snapshot: dict, decision: dict, config: dict
    ) -> None:
        if self.write_journal is not None:
            self.write_journal.defer(
                "setup_insert",
                lambda repository: apply_setup_insert(
                    repository, setup, snapshot, decision, config
                ),
            )
            return
        await apply_setup_insert(self.repository, setup, snapshot, decision, config)

    @staticmethod
    def _state_label(state: str | None) -> str:
        labels = {
            "SETUP_DETECTED": "策略结构已形成",
            "WAIT_LOWER_TF_CONFIRMATION": "等待次级周期确认",
            "WAIT_PULLBACK_CONFIRMATION": "等待反抽/回踩确认",
            "LONG_TRIGGERED": "多头策略已触发",
            "SHORT_TRIGGERED": "空头策略已触发",
            "TREND_FOLLOW_TRIGGERED": "强趋势追随已触发",
            "BREAKDOWN_TRIGGERED": "破位跟随已触发",
            "BREAKOUT_TRIGGERED": "突破跟随已触发",
            "MOVE_MISSED": "原计划入场已错过",
            "WAIT_RETEST_AFTER_MISSED_MOVE": "错过后等待反抽/回踩",
            "TP1_HIT": "第一目标已触发",
            "TP2_HIT": "第二目标已触发",
            "STOP_HIT": "止损/失效已触发",
            "SETUP_EXPIRED": "策略计划已过期",
            "SETUP_INVALIDATED": "策略结构已失效",
            "INVALID_PLAN_LEVELS": "策略价位无效",
        }
        return labels.get(str(state), str(state or ""))

    async def _auto_save(
        self,
        instrument_id: str,
        timeframe: str,
        snapshot: dict,
        decision: dict,
        config: dict,
    ) -> None:
        row = self._build_signal_row(
            signal_key=f"strategy-auto-{uuid4()}",
            instrument_id=instrument_id,
            timeframe=timeframe,
            snapshot=snapshot,
            decision=decision,
            config=config,
            source="ai_strategy_auto",
        )
        if self.write_journal is not None:
            self.write_journal.defer(
                "signal_insert",
                lambda repository: apply_signal_insert(repository, row, auto_save=True),
            )
            return
        await apply_signal_insert(self.repository, row, auto_save=True)

    async def save_signal(self, instrument_id: str, timeframe: str) -> dict:
        bundle = await self.get_bundle(instrument_id, timeframe, enqueue_refresh=False)
        if (
            bundle.get("cache_state") in {"missing", "updating", "error"}
            or bundle.get("rule_version_state") == "historical"
            or not bundle.get("decision")
            or not is_usable_price(bundle.get("current_price"))
        ):
            raise StrategySignalUnavailable("暂无可保存的策略信号，请等待后台刷新完成后再保存。")
        snapshot = bundle["snapshot"]
        decision = bundle["decision"]
        config = snapshot.get("config", {})
        input_hash = _json_hash({"snapshot": snapshot, "decision": decision})
        signal_key = f"strategy-{uuid4()}"
        await self._persist_signal(
            signal_key=signal_key,
            instrument_id=bundle["instrument_id"],
            timeframe=bundle["timeframe"],
            snapshot=snapshot,
            decision=decision,
            config=config,
            source="ai_strategy_v16",
            input_hash=input_hash,
            bundle=bundle,
        )
        return {
            "signal_key": signal_key,
            "decision_id": signal_key,
            "input_hash": input_hash,
            "model_version": str(
                config.get("model_versions", {}).get("strategy_model", "strategy-signal-v1.6")
            ),
            "config_version": str(config.get("version", "market-strategy-signal-v1.6")),
            "payload": bundle,
        }

    def _build_signal_row(
        self,
        *,
        signal_key: str,
        instrument_id: str,
        timeframe: str,
        snapshot: dict,
        decision: dict,
        config: dict,
        source: str,
        input_hash: str | None = None,
        bundle: dict | None = None,
    ) -> StrategySignal:
        primary = decision.get("primary_strategy") or {}
        model_version = str(
            config.get("model_versions", {}).get("strategy_model", "strategy-signal-v1.6")
        )
        config_version = str(config.get("version", "market-strategy-signal-v1.6"))
        metadata = {
            "model_version": model_version,
            "config_version": config_version,
            "entry_mode": primary.get("entry_mode") or decision.get("entry_mode"),
            "take_profit_2": _decimal(primary.get("take_profit_2")),
            "entry_conditions": primary.get("entry_conditions")
            or decision.get("confirmation_criteria", []),
            "invalidation_rules": primary.get("invalidation_rules")
            or decision.get("invalidation_criteria", []),
            "trigger_diagnostics": decision.get("trigger_diagnostics"),
        }
        if decision.get("active_setup"):
            metadata["setup_version"] = "v1.7"
            metadata["setup"] = _jsonable(decision["active_setup"])
            metadata["last_lifecycle_state"] = decision.get("strategy_state")
        if input_hash:
            metadata["input_hash"] = input_hash
        if bundle:
            metadata["payload"] = _jsonable(bundle)
        return StrategySignal(
            signal_key=signal_key,
            recommendation_id=None,
            template_key=primary.get("pattern_type"),
            signal_type="market_strategy_signal",
            instrument_id=instrument_id,
            timeframe=timeframe,
            signal_ts=_utc_now(),
            direction=decision.get("strategy_bias", "neutral"),
            signal_state=decision.get("strategy_state", "NO_EDGE"),
            confidence_score=_decimal(decision.get("confidence_score")),
            entry_price=_decimal(primary.get("entry_price")),
            stop_loss_price=_decimal(primary.get("stop_price")),
            take_profit_price=_decimal(primary.get("take_profit_1")),
            risk_reward_ratio=_decimal(decision.get("risk_reward_ratio")),
            position_size_pct=_decimal(primary.get("capital_pct")),
            signal_source=source,
            trigger_indicators_json=decision.get("entry_checklist", []),
            context_snapshot_json=_jsonable(snapshot),
            market_condition_json=_jsonable(
                {
                    "state": decision.get("strategy_state"),
                    "bias": decision.get("strategy_bias"),
                    "scores": {
                        "long": decision.get("long_score"),
                        "short": decision.get("short_score"),
                        "neutral": decision.get("neutral_score"),
                    },
                }
            ),
            # JSON has no Decimal type; preserve exact numeric values as text.
            metadata_json=_jsonable(metadata),
        )

    async def _persist_signal(
        self,
        *,
        signal_key: str,
        instrument_id: str,
        timeframe: str,
        snapshot: dict,
        decision: dict,
        config: dict,
        source: str,
        input_hash: str | None = None,
        bundle: dict | None = None,
    ) -> None:
        row = self._build_signal_row(
            signal_key=signal_key,
            instrument_id=instrument_id,
            timeframe=timeframe,
            snapshot=snapshot,
            decision=decision,
            config=config,
            source=source,
            input_hash=input_hash,
            bundle=bundle,
        )
        if self.write_journal is not None:
            self.write_journal.defer(
                "signal_insert",
                lambda repository: apply_signal_insert(repository, row, auto_save=False),
            )
            return
        await apply_signal_insert(self.repository, row, auto_save=False)

    def _missing_payload(
        self,
        instrument_id: str,
        timeframe: str,
        *,
        refresh_enqueued: bool,
        refresh_task_key: str | None = None,
    ) -> dict:
        now = _utc_now()
        return {
            "instrument_id": instrument_id,
            "timeframe": timeframe,
            "generated_at": now,
            "current_price": None,
            "status": "updating" if refresh_enqueued else "missing",
            "cache_state": "missing",
            "freshness_state": "missing",
            "source_age_seconds": None,
            "status_message": "暂无策略快照，后台正在准备当前标的与周期的数据。"
            if refresh_enqueued
            else "暂无策略快照。",
            "snapshot": {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                "data_quality": {"score": 0, "statuses": {}, "candles_count": 0},
                "dependency_state": {},
            },
            "decision": self._empty_decision(),
            "review_summary": {},
            "iteration_proposals": [],
            "dependency_state": {},
            "refresh_enqueued": refresh_enqueued,
            "refresh_task_key": refresh_task_key,
            "snapshot_at": None,
            "data_ts": None,
            "expires_at": expires_at_for_strategy(timeframe, now),
            "source_version": CACHE_SOURCE_VERSION,
        }

    @staticmethod
    def _empty_decision() -> dict:
        plan = {
            "pattern_type": None,
            "pattern_label": "暂无策略",
            "direction": "neutral",
            "capital_pct": 0,
            "max_leverage": 0,
            "entry_conditions": [],
            "invalidation_rules": [],
        }
        return {
            "strategy_state": "NO_EDGE",
            "strategy_state_label": "多空不明",
            "strategy_permission": "observe_only",
            "strategy_permission_label": "仅观察",
            "strategy_bias": "neutral",
            "strategy_bias_label": "中性",
            "long_score": 0,
            "short_score": 0,
            "neutral_score": 100,
            "dominant_direction": "neutral",
            "direction_confidence": None,
            "confidence_score": None,
            "execution_score": 0,
            "risk_score": 100,
            "data_quality_score": 0,
            "conflict_score": 0,
            "components": {},
            "risk_reward": {},
            "long_plan": plan,
            "short_plan": plan,
            "primary_strategy": plan,
            "alternative_strategy": plan,
            "backup_strategy": plan,
            "entry_checklist": [],
            "gates": [],
            "no_trade_reasons": ["暂无策略快照，等待后台预计算完成。"],
            "conflict_reasons": [],
            "evidence_matrix": [],
            "review_tags": [],
            "explain": ["当前没有可用策略快照，需等待后台预计算完成。"],
            "generated_at": _utc_now().isoformat(),
        }
