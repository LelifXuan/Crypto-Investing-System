from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select

from app.db.models.market import (
    StrategySignal,
    StrategySignalOutcome,
    StrategySignalReviewObservation,
)
from app.repositories.market_repository import MarketRepository
from app.services.strategy_signal.observation_evidence import OBSERVATION_VERSION
from app.services.strategy_signal.outcome_engine import StrategyOutcomeEngine
from app.services.strategy_signal.review_storage import review_storage_available

logger = logging.getLogger(__name__)

_CLOSED_OUTCOMES = frozenset({"tp1_hit", "tp2_hit", "stop_hit", "window_expired"})
REVIEW_STATISTICS_VERSION = "strategy-review-statistics-v2"


def _record_identity(
    item: StrategySignal | StrategySignalOutcome | StrategySignalReviewObservation,
) -> tuple:
    """Match the persisted identity, including asset and UTC signal clock."""
    timestamp = item.signal_ts
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    else:
        timestamp = timestamp.astimezone(UTC)
    return item.signal_key, item.instrument_id, item.timeframe, timestamp


def _ambiguous(outcome: StrategySignalOutcome) -> bool:
    return (outcome.payload_json or {}).get("hit_order") == "ambiguous_same_bar"


class ReviewEngine:
    def __init__(self, repository: MarketRepository) -> None:
        self.repository = repository

    async def build_review(
        self,
        instrument_id: str | None = None,
        timeframe: str | None = None,
        *,
        limit: int = 100,
        update_outcomes: bool = True,
    ) -> dict[str, Any]:
        if update_outcomes:
            try:
                await StrategyOutcomeEngine(self.repository).update_signal_outcomes(
                    instrument_id=instrument_id,
                    timeframe=timeframe,
                    limit=limit,
                )
            except Exception:
                logger.exception("failed to update strategy signal outcomes before review")
                # The update may already have written some outcomes or left the
                # session unusable. Let the transaction owner roll everything back.
                raise

        stmt = select(StrategySignal).where(StrategySignal.signal_type == "market_strategy_signal")
        if instrument_id:
            stmt = stmt.where(StrategySignal.instrument_id == instrument_id)
        if timeframe:
            stmt = stmt.where(StrategySignal.timeframe == timeframe)
        stmt = stmt.order_by(desc(StrategySignal.signal_ts)).limit(limit)
        result = await self.repository.session.execute(stmt)
        signals = list(result.scalars().all())

        signal_keys = [item.signal_key for item in signals]
        outcomes_by_key: dict[tuple, StrategySignalOutcome | StrategySignalReviewObservation] = {}
        unverified_by_key: dict[tuple, StrategySignalOutcome | StrategySignalReviewObservation] = {}
        legacy_unverified: dict[tuple, StrategySignalOutcome] = {}
        storage_missing = False
        if signal_keys:
            outcome_result = await self.repository.session.execute(
                select(StrategySignalOutcome).where(
                    StrategySignalOutcome.signal_key.in_(signal_keys)
                )
            )
            signal_identities = {_record_identity(item): item for item in signals}
            validator = StrategyOutcomeEngine(self.repository)
            for o in outcome_result.scalars().all():
                identity = _record_identity(o)
                if identity in signal_identities and o.signal_type == "market_strategy_signal":
                    if validator.is_verified_observation(signal_identities[identity], o):
                        outcomes_by_key[identity] = o
                    else:
                        unverified_by_key[identity] = o
                        legacy_unverified[identity] = o
            if await review_storage_available(self.repository.session):
                current = await self.repository.session.execute(
                    select(StrategySignalReviewObservation).where(
                        StrategySignalReviewObservation.signal_key.in_(signal_keys),
                        StrategySignalReviewObservation.observation_version == OBSERVATION_VERSION,
                    )
                )
                for o in current.scalars().all():
                    identity = _record_identity(o)
                    if (
                        identity not in signal_identities
                        or o.signal_type != "market_strategy_signal"
                    ):
                        continue
                    if validator.is_verified_observation(signal_identities[identity], o):
                        outcomes_by_key[identity] = o
                    elif identity not in outcomes_by_key:
                        unverified_by_key[identity] = o
            else:
                storage_missing = True
            # A verified new result supersedes an unverified old result for
            # statistics; the old record itself is retained separately.
            for identity in outcomes_by_key:
                unverified_by_key.pop(identity, None)

        state_counts = Counter(item.signal_state for item in signals)
        direction_counts = Counter(item.direction for item in signals)
        outcome_statuses = [
            "ambiguous" if _ambiguous(o) else o.outcome_status for o in outcomes_by_key.values()
        ]
        outcome_counts = Counter(outcome_statuses)
        if unverified_by_key:
            outcome_counts["unverified"] = len(unverified_by_key)

        latest_records = self._build_latest_records(
            signals, outcomes_by_key, unverified_by_key, legacy_unverified
        )

        closed = [
            outcome
            for outcome in outcomes_by_key.values()
            if outcome.outcome_status in _CLOSED_OUTCOMES and not _ambiguous(outcome)
        ]
        cls = len(closed)
        tp1_hits = sum(1 for outcome in closed if outcome.outcome_status in {"tp1_hit", "tp2_hit"})
        sl_hits = sum(1 for outcome in closed if outcome.outcome_status == "stop_hit")
        mfes = [float(o.mfe or 0) for o in outcomes_by_key.values() if o.mfe is not None]
        maes = [float(o.mae or 0) for o in outcomes_by_key.values() if o.mae is not None]

        ambiguous_count = sum(1 for outcome in outcomes_by_key.values() if _ambiguous(outcome))
        active = sum(
            1
            for o in outcomes_by_key.values()
            if o.outcome_status == "active" and not _ambiguous(o)
        )
        insufficient = sum(
            1
            for o in outcomes_by_key.values()
            if o.outcome_status == "insufficient_data" and not _ambiguous(o)
        )
        summary = {
            "statistics_version": REVIEW_STATISTICS_VERSION,
            "metrics_scope": "signal_diagnostic_not_trade_pnl",
            "observation_version": OBSERVATION_VERSION,
            "observation_basis": "posthoc_price_estimate_not_account_pnl",
            "sample_status": "descriptive_only" if cls else "insufficient_sample",
            "total_signals": len(signals),
            "closed_signals": cls,
            "active_signals": active,
            "pending_signals": len(signals) - len(outcomes_by_key) - len(unverified_by_key),
            "insufficient_data_signals": insufficient,
            "ambiguous_signals": ambiguous_count,
            "unverified_signals": len(unverified_by_key),
            "unknown_outcome_signals": len(outcomes_by_key)
            - cls
            - active
            - insufficient
            - ambiguous_count,
            "tp1_hit_rate": round(tp1_hits / cls * 100, 1) if cls > 0 else None,
            "stop_hit_rate": round(sl_hits / cls * 100, 1) if cls > 0 else None,
            # Active signals have no closed outcome and must not be counted
            # against a denominator containing closed signals only.
            "expectation_match_rate": round(tp1_hits / cls * 100, 1) if cls > 0 else None,
            "avg_mfe": round(sum(mfes) / len(mfes) * 100, 2) if mfes else None,
            "avg_mae": round(sum(maes) / len(maes) * 100, 2) if maes else None,
        }

        review_warnings: list[str] = []
        if outcomes_by_key:
            review_warnings.append(
                "事后估算：历史信号观察假设按计划价格成交，未计费用；不代表实际成交或账户盈亏，"
                "观察来源可能不同于信号报价来源，也不能还原价格来源的历史修订"
            )
        reconstructed = sum(identity in outcomes_by_key for identity in legacy_unverified)
        if reconstructed:
            review_warnings.append(
                f"有 {reconstructed} 条旧结果无法核验，原记录保留；当前显示事后估算"
            )
        if unverified_by_key:
            review_warnings.append(
                f"有 {len(unverified_by_key)} 条结果无法核验来源、闭合K线或计算结果，未计入统计"
            )
        if storage_missing:
            review_warnings.append(
                "复盘新口径的数据表缺失或结构不匹配，旧结果保留，后台重算暂不可用"
            )
        if not cls:
            review_warnings.append("没有可评估的已结束样本，命中率不可计算")
        if ambiguous_count > 0:
            review_warnings.append(
                f"有 {ambiguous_count} 条在同根 K 线内 TP/SL 同时触及，缺少更低周期确认"
            )
        if outcome_counts.get("insufficient_data", 0) > 0:
            review_warnings.append(
                f"有 {outcome_counts['insufficient_data']} 条后续 K 线不足，无法评估"
            )

        by_state = {k: v for k, v in state_counts.items()}
        by_direction = {k: v for k, v in direction_counts.items()}
        by_outcome = {k: v for k, v in outcome_counts.items()}

        return {
            "instrument_id": instrument_id,
            "timeframe": timeframe,
            "generated_at": datetime.now(UTC),
            "summary": summary,
            "latest_records": latest_records,
            "outcome_windows": {"1bar": {}, "3bar": {}, "6bar": {}, "12bar": {}, "24bar": {}},
            "by_state": by_state,
            "by_direction": by_direction,
            "by_outcome": by_outcome,
            "review_warnings": review_warnings,
            "total_signals": len(signals),
            "state_counts": dict(state_counts),
            "direction_counts": dict(direction_counts),
            "outcome_counts": dict(outcome_counts),
            "confidence_buckets": self._confidence_buckets(signals),
            "latest_signals": latest_records,
        }

    def _build_latest_records(
        self,
        signals: list[StrategySignal],
        outcomes: dict[tuple, StrategySignalOutcome | StrategySignalReviewObservation],
        unverified: dict[tuple, StrategySignalOutcome | StrategySignalReviewObservation],
        legacy_unverified: dict[tuple, StrategySignalOutcome],
    ) -> list[dict[str, Any]]:
        records = []
        for item in signals[:30]:
            o = outcomes.get(_record_identity(item))
            record = {
                "signal_key": item.signal_key,
                "instrument_id": item.instrument_id,
                "timeframe": item.timeframe,
                "state": item.signal_state,
                "direction": item.direction,
                "confidence_score": float(item.confidence_score or 0),
                "risk_reward_ratio": float(item.risk_reward_ratio or 0),
                "entry_price": float(item.entry_price) if item.entry_price else None,
                "stop_loss_price": float(item.stop_loss_price) if item.stop_loss_price else None,
                "take_profit_price": float(item.take_profit_price)
                if item.take_profit_price
                else None,
                "signal_ts": item.signal_ts.isoformat(),
                "signal_source": item.signal_source,
            }
            if o is not None:
                evidence = (o.payload_json or {}).get("observation_evidence") or {}
                record["observation_version"] = evidence.get("version")
                record["observation_basis"] = "posthoc_price_estimate_not_account_pnl"
                old = legacy_unverified.get(_record_identity(item))
                if old is not None:
                    record["legacy_unverified_original_status"] = old.outcome_status
                record["outcome_status"] = "ambiguous" if _ambiguous(o) else o.outcome_status
                record["return_1"] = float(o.return_1) if o.return_1 is not None else None
                record["return_6"] = float(o.return_6) if o.return_6 is not None else None
                record["return_24"] = float(o.return_24) if o.return_24 is not None else None
                record["mfe"] = float(o.mfe) if o.mfe is not None else None
                record["mae"] = float(o.mae) if o.mae is not None else None
                record["stop_hit_first"] = None if _ambiguous(o) else o.stop_hit_first
                record["take_profit_hit_first"] = None if _ambiguous(o) else o.take_profit_hit_first
                record["hit_ambiguous"] = (
                    o.payload_json.get("hit_order") == "ambiguous_same_bar"
                    if o.payload_json
                    else False
                )
            else:
                legacy = unverified.get(_record_identity(item))
                record["outcome_status"] = "unverified" if legacy is not None else "pending"
                if legacy is not None:
                    record["unverified_original_status"] = legacy.outcome_status
                record["return_1"] = None
                record["return_6"] = None
                record["return_24"] = None
                record["mfe"] = None
                record["mae"] = None
                record["stop_hit_first"] = None
                record["take_profit_hit_first"] = None
                record["hit_ambiguous"] = None if legacy is not None else False
            records.append(record)
        return records

    @staticmethod
    def _confidence_buckets(signals: list[StrategySignal]) -> dict[str, int]:
        buckets = {"0-40": 0, "40-60": 0, "60-75": 0, "75+": 0}
        for item in signals:
            score = float(item.confidence_score or 0)
            if score < 40:
                buckets["0-40"] += 1
            elif score < 60:
                buckets["40-60"] += 1
            elif score < 75:
                buckets["60-75"] += 1
            else:
                buckets["75+"] += 1
        return buckets
