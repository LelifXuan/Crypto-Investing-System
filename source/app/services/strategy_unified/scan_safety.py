"""Withdraw malformed execution plans from a published scan's read view."""

from decimal import Decimal
from typing import Any

from app.services.strategy_signal.input_contract import is_usable_price


def _valid_levels(item: dict[str, Any]) -> bool:
    zone = item.get("entry_zone")
    if not isinstance(zone, list) or not zone or not all(is_usable_price(value) for value in zone):
        return False
    values = [item.get("stop_loss"), item.get("take_profit_1"), item.get("horizon_target")]
    if not all(is_usable_price(value) for value in values):
        return False
    entries = [Decimal(str(value)) for value in zone]
    stop, first_target, horizon_target = (Decimal(str(value)) for value in values)
    if item.get("direction") == "LONG":
        return stop < min(entries) and max(entries) < first_target < horizon_target
    if item.get("direction") == "SHORT":
        return stop > max(entries) and min(entries) > first_target > horizon_target
    return False


def guard_scan_execution(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a safe projection without rewriting the stored scan or its history."""
    raw_matrix = payload.get("matrix")
    if not isinstance(raw_matrix, list):
        return {**payload, "matrix": [], "ranked": []}
    matrix: list[dict[str, Any]] = []
    withdrawn = 0
    for item in raw_matrix:
        if not isinstance(item, dict):
            continue
        levels_valid = _valid_levels(item) if item.get("qualified") is True else False
        fresh = item.get("cache_state") == "fresh"
        if item.get("qualified") is not True or (fresh and levels_valid):
            matrix.append(item)
            continue
        withdrawn += 1
        reasons = item.get("qualification_reasons")
        reasons = list(reasons) if isinstance(reasons, list) else []
        reason = "invalid_execution_levels" if not levels_valid else "data_not_fresh"
        if reason not in reasons:
            reasons.append(reason)
        historical = levels_valid and item.get("cache_state") in {"stale", "stale_revalidating"}
        matrix.append(
            {
                **item,
                "cache_state": "stale" if historical else "missing",
                "qualified": False,
                "qualification_reasons": reasons,
                "direction": item.get("direction") if historical else "WAIT",
                "direction_label": item.get("direction_label") if historical else "计划待核验",
                "position_cap": "observe",
                "leverage_hint": "仅观察",
                "summary": "历史计划，更新后再评估。"
                if historical
                else "交易计划关键价位未通过核验。",
                "entry_zone": [],
                "stop_loss": None,
                "take_profit_1": None,
                "horizon_target": None,
                "risk_reward": None,
                "first_risk_reward": None,
                "expected_move_pct": None,
            }
        )
    ranked = [
        item
        for item in matrix
        if item.get("cache_state") == "fresh"
        and item.get("qualified") is True
        and _valid_levels(item)
    ]

    def score(item: dict[str, Any]) -> float:
        try:
            value = float(item.get("score") or 0)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return value if value == value and abs(value) != float("inf") else 0.0

    ranked.sort(key=score, reverse=True)
    result = {**payload, "matrix": matrix, "ranked": ranked}
    if withdrawn:
        meta = dict(payload.get("cache_meta") or {})
        meta.update(
            cells_ready=sum(item.get("cache_state") == "fresh" for item in matrix),
            cells_pending=sum(item.get("cache_state") != "fresh" for item in matrix),
            opportunities_found=len(ranked),
            ranked_candidates=len(ranked),
            message="部分交易计划数据未通过核验，已撤下并等待更新。",
        )
        result["cache_meta"] = meta
    return result
