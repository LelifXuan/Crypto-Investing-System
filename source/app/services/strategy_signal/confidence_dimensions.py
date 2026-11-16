from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class ConfidenceBucket:
    key: str
    label: str
    score: float | None
    weight: float
    impact: str
    reason: str
    missing: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "score": round(float(self.score), 2) if self.score is not None else None,
            "weight": round(float(self.weight), 4),
            "impact": self.impact,
            "reason": self.reason,
            "missing": self.missing,
        }


def _clamp(value: Any, lower: float = 0.0, upper: float = 100.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return lower
    if number != number:
        return lower
    return max(lower, min(upper, number))


def _score01(value: Any, default: float = 50.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if abs(number) <= 1.0:
        return _clamp(number * 100.0)
    return _clamp(number)


def _directional_strength(scores: Any) -> float:
    long_score = _score01(getattr(scores, "long_score", 0.0), 0.0)
    short_score = _score01(getattr(scores, "short_score", 0.0), 0.0)
    neutral = _score01(getattr(scores, "neutral_score", 0.0), 0.0)
    return _clamp(max(long_score, short_score) - neutral * 0.20)


def _impact(score: float) -> str:
    if score >= 70:
        return "support"
    if score <= 45:
        return "drag"
    return "neutral"


def _reliability_label(score: float) -> str:
    if score >= 80:
        return "高置信度"
    if score >= 65:
        return "中高置信度"
    if score >= 50:
        return "中等置信度"
    if score >= 35:
        return "低置信度"
    return "证据不足"


def _bucket(key, label, score, weight, reason, missing=False):
    score = _clamp(score) if score is not None else None
    return ConfidenceBucket(
        key=key,
        label=label,
        score=score,
        weight=weight,
        impact=_impact(score) if score is not None else "missing",
        reason=reason,
        missing=missing,
    )


def build_confidence_report(snapshot: dict[str, Any], scores: Any) -> dict[str, Any]:
    data_quality = _score01(getattr(scores, "data_quality_score", None), 50.0)
    conflict = _score01(getattr(scores, "conflict_score", None), 0.0)
    score_map = snapshot.get("score_map") or snapshot.get("signals") or {}
    divergence_values = [
        snapshot.get(key, score_map.get(key))
        for key in ("divergence_support_long", "divergence_support_short")
    ]
    divergence_missing = any(value is None for value in divergence_values)
    rr_long = _score01(getattr(scores, "rr_long", None), 50.0)
    rr_short = _score01(getattr(scores, "rr_short", None), 50.0)

    def sm(name, default=50.0):
        return _score01(score_map.get(name, snapshot.get(name, default)), default)

    momentum_evidence = snapshot.get("momentum_evidence") or {}
    momentum_missing = bool(momentum_evidence.get("required_missing")) or momentum_evidence.get(
        "status"
    ) in {"partial", "unavailable"}

    event_risk = _score01(score_map.get("event_risk", 50.0), 50.0)
    event_confidence = _clamp(100.0 - max(0.0, event_risk - 45.0) * 1.4)
    conflict_confidence = _clamp(100.0 - conflict)
    directional = _directional_strength(scores)

    buckets = [
        _bucket(
            "data_integrity",
            "数据完整性",
            data_quality,
            0.14,
            "K 线、指标、结构、监控快照的覆盖程度。",
            data_quality < 45,
        ),
        _bucket(
            "freshness",
            "数据新鲜度",
            sm("freshness", data_quality),
            0.08,
            "缓存与最新行情的时间差。",
        ),
        _bucket(
            "multi_timeframe",
            "多周期一致性",
            sm("mtf_trend_bullish", 50.0),
            0.10,
            "不同周期是否支持同一方向。",
        ),
        _bucket(
            "structure",
            "结构形态",
            max(sm("bullish_structure"), sm("bearish_structure")),
            0.10,
            "支撑阻力、摆动结构和经典形态证据。",
        ),
        _bucket(
            "momentum",
            "动量与量能",
            None
            if momentum_missing
            else max(
                sm("momentum_short"),
                sm("momentum_mid"),
                sm("momentum_long"),
                sm("momentum_short_bearish"),
                sm("momentum_mid_bearish"),
                sm("momentum_long_bearish"),
                sm("volume_confirmation"),
            ),
            0.10,
            "动量历史不足，暂不能评估。"
            if momentum_missing
            else "趋势加速度、RSI/MACD、成交量确认。",
            momentum_missing,
        ),
        _bucket(
            "flow",
            "成交量确认",
            max(sm("volume_proxy_confirmation"), sm("volume_confirmation")),
            0.08,
            "OBV、成交量和量价配合质量。",
        ),
        _bucket(
            "technical_risk",
            "背离风险",
            None if divergence_missing else max(_score01(value) for value in divergence_values),
            0.08,
            "背离数据不足，暂无法评估。"
            if divergence_missing
            else "RSI、MACD、CCI、OBV、KDJ 等 OHLCV 背离风险。",
            divergence_missing,
        ),
        _bucket(
            "execution",
            "执行与流动性",
            sm("execution_quality", 55.0),
            0.08,
            "策略价位、波动和执行计划的可执行性。",
        ),
        _bucket(
            "risk_reward",
            "风险收益比",
            max(rr_long, rr_short),
            0.10,
            "止损距离、目标空间和风险收益比。",
        ),
        _bucket(
            "event_risk",
            "事件风险",
            event_confidence,
            0.07,
            "宏观、监管、交易所、项目公告事件窗口。",
        ),
        _bucket(
            "conflict",
            "信号冲突",
            conflict_confidence,
            0.09,
            "多系统、多周期和指标之间的相互矛盾程度。",
        ),
        _bucket(
            "regime_fit",
            "行情状态适配",
            max(sm("regime_fit_long"), sm("regime_fit_short"), directional),
            0.08,
            "当前趋势/震荡/高波动 regime 与策略模板的匹配度。",
        ),
    ]
    total_weight = sum(b.weight for b in buckets) or 1.0
    # Missing evidence contributes no earned confidence; keep its weight in
    # the denominator so missing data cannot inflate the other observations.
    weighted = sum((b.score or 0.0) * b.weight for b in buckets) / total_weight
    if data_quality < 40:
        weighted = min(weighted, 48.0)
    elif data_quality < 55:
        weighted = min(weighted, 62.0)
    confidence_score = round(_clamp(weighted), 2)

    drags = [b.label for b in buckets if b.impact in {"drag", "missing"}][:3]
    summary = (
        f"{_reliability_label(confidence_score)}：主要证据链较完整，但仍需结合止损和仓位控制。"
        if not drags
        else f"{_reliability_label(confidence_score)}：{'、'.join(drags)} 对策略信心形成拖累，已纳入置信度折扣。"
    )

    return {
        "confidence_score": confidence_score,
        "reliability_label": _reliability_label(confidence_score),
        "confidence_buckets": [b.as_dict() for b in buckets],
        "summary": summary,
    }
