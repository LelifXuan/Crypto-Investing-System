# ruff: noqa: E501
from __future__ import annotations

from typing import Any, Mapping

from app.core.evidence_availability import finite_score, macro_judgement_available

from .contracts import (
    MarketDimension,
    as_mapping,
    evidence_confidence,
    get_value,
    pick_context,
)


class MacroRegimeEngine:
    def compute(self, contexts: Mapping[str, Any]) -> MarketDimension:
        daily = pick_context(contexts, primary="1d", fallback=("1w", "4h"))
        macro_features = as_mapping(get_value(daily, "macro_features"))
        macro_overview = as_mapping(get_value(daily, "macro_overview"))
        event_features = as_mapping(get_value(daily, "event_features"))
        operation_bias = str(
            macro_features.get("operation_bias")
            or macro_overview.get("operation_bias")
            or "unknown"
        )
        regime_key = str(
            macro_features.get("regime_key") or macro_overview.get("regime_key") or "unknown"
        )
        event_state = str(
            event_features.get("event_window_status")
            or event_features.get("event_window_state")
            or "normal"
        )
        lower_bias = f"{operation_bias} {regime_key}".lower()
        available = macro_judgement_available({**macro_overview, **macro_features})
        score = finite_score(macro_features.get("total_score"))
        if score is None:
            score = finite_score(macro_overview.get("total_score"))
        if event_state.lower() in {"locked", "event_locked", "high", "risk_off"}:
            state = "EVENT_LOCKED"
            bias = "NEUTRAL"
            score = 50.0
            human = "宏观事件窗口触发，本轮交易权限优先受事件约束。"
            evidence = [human]
        elif not available:
            state = "DATA_MISSING"
            bias = "UNKNOWN"
            score = None
            human = "宏观证据不足，本轮宏观维度不形成方向判断。"
            evidence = [human]
        elif any(key in lower_bias for key in ("risk_on", "support", "loose", "bull", "positive")):
            state = "RISK_APPETITE_SUPPORTIVE"
            bias = "LONG"
            human = "宏观环境风险偏好回升，对多头仓位更友好；但仍需要价格结构或资金流确认后再执行。"
            evidence = [human]
        elif any(
            key in lower_bias for key in ("risk_off", "tight", "bear", "pressure", "negative")
        ):
            state = "RISK_APPETITE_PRESSURE"
            bias = "SHORT"
            human = "宏观风险偏好承压；需结合价格结构和资金证据核验，不由宏观单独生成入场。"
            evidence = [human]
        else:
            state = "MACRO_NEUTRAL"
            human = "可用宏观信号偏中性，未形成方向性结论。"
            bias = "NEUTRAL"
            evidence = [human]
        freshness = str(as_mapping(get_value(daily, "cache_meta")).get("cache_state") or "unknown")
        confidence = evidence_confidence(
            freshness=freshness,
            consistency=1.0 if state not in {"DATA_MISSING", "MACRO_NEUTRAL"} else 0.4,
            coverage=1.0 if available else 0.0,
        )
        if state == "DATA_MISSING":
            confidence = 0.0
        return MarketDimension(
            key="macro_regime",
            label="宏观环境",
            state=state,
            bias=bias,
            horizon_impact=["strategic", "tactical"],
            score=score,
            confidence=confidence,
            evidence=evidence,
            source_modules=["MacroOverviewService", "MarketContextBuilder"],
            freshness=freshness,
            details={
                "operation_bias": operation_bias,
                "regime_key": regime_key,
                "event_window_status": event_state,
                "human_explanation": human,
            },
        )
