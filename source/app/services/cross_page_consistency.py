"""Resolve the monitoring headline from the published strategy decision.

The technical summary remains evidence. The global direction must be the
backend's canonical daily decision, so pages never publish rival verdicts.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

MAX_PUBLICATION_SKEW = timedelta(hours=6)


def _utc(value: datetime | str | None) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _direction(value: Any) -> str | None:
    text = str(value or "").strip().upper()
    if text in {"LONG", "BULLISH", "偏多", "做多"}:
        return "LONG"
    if text in {"SHORT", "BEARISH", "偏空", "做空"}:
        return "SHORT"
    if text in {"WAIT", "NEUTRAL", "NONE", "中性", "等待"}:
        return "WAIT"
    return None


def _timeframe_node(payload: Mapping[str, Any], timeframe: str) -> Mapping[str, Any]:
    stack = payload.get("timeframe_stack")
    if isinstance(stack, list):
        for item in stack:
            if isinstance(item, Mapping) and item.get("timeframe") == timeframe:
                return item
    elif isinstance(stack, Mapping):
        item = stack.get(timeframe)
        if isinstance(item, Mapping):
            return item
    return {}


def compare_published_conclusions(
    monitoring_summary: Mapping[str, Any] | None,
    unified_strategy: Mapping[str, Any] | None,
    *,
    instrument_id: str,
    timeframe: str,
    monitoring_snapshot_at: datetime | str | None,
    strategy_snapshot_at: datetime | str | None,
    monitoring_cache_state: str,
    strategy_cache_state: str,
) -> dict[str, Any]:
    """Return one auditable cross-page verdict for the same instrument/timeframe.

    Stale or widely separated publications cannot prove a directional
    contradiction. A 4h move against an aligned daily view is recorded as a
    horizon divergence, separate from a same-timeframe conflict.
    """
    summary = monitoring_summary if isinstance(monitoring_summary, Mapping) else {}
    strategy = unified_strategy if isinstance(unified_strategy, Mapping) else {}
    monitor_at = _utc(monitoring_snapshot_at)
    strategy_at = _utc(strategy_snapshot_at)
    monitor_direction = _direction(summary.get("technical_bias") or summary.get("bias"))
    node = _timeframe_node(strategy, timeframe)
    strategy_direction = _direction(node.get("direction"))
    trade = strategy.get("trade_decision")
    trade = trade if isinstance(trade, Mapping) else {}
    lower_node = _timeframe_node(strategy, "4h") if timeframe == "1d" else {}
    lower_direction = _direction(lower_node.get("direction"))
    result: dict[str, Any] = {
        "status": "unavailable",
        "instrument_id": instrument_id,
        "timeframe": timeframe,
        "monitoring_direction": monitor_direction,
        "strategy_direction": strategy_direction,
        "strategy_confidence": node.get("confidence"),
        "lower_timeframe_direction": lower_direction,
        "canonical_side": _direction(trade.get("side")),
        "canonical_permission": trade.get("permission"),
        "monitoring_snapshot_at": monitor_at.isoformat() if monitor_at else None,
        "strategy_snapshot_at": strategy_at.isoformat() if strategy_at else None,
        "strategy_snapshot_id": strategy.get("snapshot_key"),
        "message": "监控与统一策略的同周期快照尚未齐备，跨页方向待核验。",
    }
    if not summary or not strategy or not monitor_at or not strategy_at:
        return result
    # A cache key is not proof that its payload belongs to this instrument.
    # Missing identity remains compatible with older frozen publications.
    if strategy.get("instrument_id") not in (None, instrument_id) or node.get(
        "instrument_id"
    ) not in (None, instrument_id):
        return result
    if (
        monitoring_cache_state != "fresh"
        or strategy_cache_state != "fresh"
        or abs(monitor_at - strategy_at) > MAX_PUBLICATION_SKEW
    ):
        result["status"] = "stale_sources"
        result["message"] = "监控与统一策略快照不同步，暂不作跨页方向结论。"
        return result
    freshness = str(node.get("freshness") or "").lower()
    if freshness in {"stale", "usable_stale", "expired"}:
        result["status"] = "stale_sources"
        result["message"] = "同周期策略仍使用旧输入，更新完成前保留原有观察。"
        return result
    if (
        not monitor_direction
        or not strategy_direction
        or freshness not in {"fresh", "ready", "live"}
    ):
        return result
    # WAIT is a completed market judgement when its input is current. It must
    # not become a missing-data state, nor a lower-timeframe disagreement.
    if strategy_direction == "WAIT":
        result["status"] = "unconfirmed"
        result["message"] = "同周期统一策略已完成判断，当前没有明确交易方向。"
        return result
    if (
        monitor_direction in {"LONG", "SHORT"}
        and strategy_direction in {"LONG", "SHORT"}
        and monitor_direction != strategy_direction
    ):
        result["status"] = "conflict"
        monitor_label = "偏多" if monitor_direction == "LONG" else "偏空"
        strategy_label = "做多" if strategy_direction == "LONG" else "做空"
        result["message"] = (
            f"{instrument_id} {timeframe} 监控技术面{monitor_label}，"
            f"同周期统一策略却为{strategy_label}；"
            "两页方向冲突，暂停全局方向性结论。"
        )
        return result
    if (
        timeframe == "1d"
        and lower_direction in {"LONG", "SHORT"}
        and str(lower_node.get("freshness") or "").lower() in {"fresh", "ready", "live"}
        and lower_node.get("instrument_id") in (None, instrument_id)
        and lower_direction != strategy_direction
    ):
        result["status"] = "timeframe_divergence"
        result["message"] = (
            f"{instrument_id} 日线与 4H 策略方向分歧；日线趋势不能直接充当短周期交易许可。"
        )
        return result
    if monitor_direction == "WAIT" or strategy_direction == "WAIT":
        result["status"] = "unconfirmed"
        result["message"] = "监控技术面与统一策略尚未形成同周期方向共识，等待确认。"
        return result
    result["status"] = "aligned"
    result["message"] = "监控技术面与统一策略同周期方向一致；交易权限仍以统一策略为准。"
    return result


def apply_check_to_monitoring_summary(
    summary: Mapping[str, Any],
    check: Mapping[str, Any],
    unified_strategy: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Publish one market conclusion while retaining technical evidence.

    2026-10-11（跨页闭环）：核验结论结构化透传（``cross_page_check``）。
    canonical 方向永远以统一策略为准，rival verdict 不进 headline；但
    ``conflict`` / ``timeframe_divergence`` 的核验信息必须显性下发——
    写入 ``main_conflict``（前端摘要卡渲染为跨页核验注记），绝不静默丢弃。
    """
    result = dict(summary)
    result["technical_regime"] = summary.get("technical_regime") or summary.get("regime")
    result["technical_bias"] = summary.get("technical_bias") or summary.get("bias")
    result["technical_range_state"] = summary.get("range_state")
    result["cross_page_check"] = {
        "status": check.get("status"),
        "message": check.get("message"),
        "instrument_id": check.get("instrument_id"),
        "timeframe": check.get("timeframe"),
        "monitoring_direction": check.get("monitoring_direction"),
        "strategy_direction": check.get("strategy_direction"),
        "strategy_snapshot_id": check.get("strategy_snapshot_id"),
    }
    trade = (unified_strategy or {}).get("trade_decision")
    ready = check.get("status") in {"aligned", "conflict", "timeframe_divergence", "unconfirmed"}
    if isinstance(trade, Mapping) and ready:
        result["trade_decision"] = dict(trade)
    canonical = check.get("strategy_direction") if ready else None
    # UI3-JOUR-001: 周期归属必须结构化下发，前端摘要格据此渲染周期徽标；
    # pending / aligned 两个分支共享同一口径，避免只有结论态才标注周期。
    timeframe_label = {"1d": "日线", "4h": "4H", "1w": "周线"}.get(
        str(check.get("timeframe")), str(check.get("timeframe") or "当前周期")
    )
    result["canonical_timeframe"] = check.get("timeframe")
    result["canonical_timeframe_label"] = timeframe_label
    if canonical == "WAIT":
        result["range_state"] = "NONE"
        result["regime"] = f"{timeframe_label}暂无交易方向"
        result["bias"] = "中性"
        result["confidence"] = _confidence(check.get("strategy_confidence"))
        symbol = str(check.get("instrument_id") or "BTC").split("-", 1)[0].upper()
        result["headline"] = f"{symbol} {timeframe_label}暂无明确交易方向。"
        reason = trade.get("primary_reason") if isinstance(trade, Mapping) else None
        result["strategy_implication"] = (
            reason.get("message") if isinstance(reason, Mapping) else None
        )
        result["trade_decision"] = None
        result["main_conflict"] = None
        result["pending_strategy"] = False
    elif canonical not in {"LONG", "SHORT"}:
        result["range_state"] = "NONE"
        result["regime"] = "等待方向确认"
        result["bias"] = "unknown"
        result["confidence"] = None
        result["headline"] = "关键周期的策略判断尚未齐备，等待后台更新后给出全局方向。"
        result["trade_decision"] = None
        result["pending_strategy"] = True
        result["main_conflict"] = None
        result["strategy_implication"] = None
    else:
        result["range_state"] = "NONE"
        result["bias"] = "偏多" if canonical == "LONG" else "偏空"
        result["regime"] = f"{timeframe_label}{'偏多' if canonical == 'LONG' else '偏空'}"
        result["confidence"] = _confidence(check.get("strategy_confidence"))
        result["pending_strategy"] = False
        label = "偏多" if canonical == "LONG" else "偏空"
        reason = trade.get("primary_reason") if isinstance(trade, Mapping) else {}
        reason_text = reason.get("message") if isinstance(reason, Mapping) else None
        symbol = str(check.get("instrument_id") or "BTC").split("-", 1)[0].upper()
        # UI3 摘要层级：headline 只承载结论短句；依据 / 阻断原因由
        # strategy_implication 单独成行（前端渲染为降权注脚），避免两句话硬接
        # 造成「结论 + 警告」混读。
        result["headline"] = f"{symbol} {timeframe_label}判断{label}。"
        if check.get("status") in {"conflict", "timeframe_divergence"}:
            # 跨页方向核验未通过：结论仍以策略为准，但核验冲突升为
            # main_conflict——闭环要求矛盾可见，不允许静默合并。
            result["main_conflict"] = check.get("message")
            result["strategy_implication"] = reason_text
        else:
            result["main_conflict"] = None
            result["strategy_implication"] = reason_text
    brief = dict(result.get("decision_brief") or {})
    rows = [dict(row) for row in brief.get("rows") or []]
    for row in rows:
        if row.get("key") == "market_situation":
            row["summary"] = result["headline"]
    brief["rows"] = rows
    alignment = dict(brief.get("source_alignment") or {})
    alignment["canonical_strategy_snapshot_id"] = check.get("strategy_snapshot_id")
    alignment["consistency"] = "canonical" if canonical in {"LONG", "SHORT", "WAIT"} else "pending"
    alignment["conflicts"] = []
    brief["source_alignment"] = alignment
    result["decision_brief"] = brief
    return result


def _confidence(value: Any) -> int | None:
    """Missing confidence is not a neutral score; non-finite inputs stay unknown."""
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return round(max(0.0, min(100.0, number))) if math.isfinite(number) else None
