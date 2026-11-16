"""Display earlier rule versions only as non-executable historical snapshots."""

from copy import deepcopy
from typing import Any

from app.services.strategy_signal.rule_version import UNIFIED_MODEL_VERSION

RULE_CHANGE_MESSAGE = "当前显示旧规则快照，仅供回看；后台正在按新规则更新。"


def current_rule(payload: dict[str, Any]) -> bool:
    return payload.get("model_version") == UNIFIED_MODEL_VERSION


def project_previous_rule(payload: dict[str, Any]) -> dict[str, Any]:
    """Tighten an old published result on a copy without changing its evidence."""
    result = deepcopy(payload)
    # Keep the full prior plans explicitly as history while the active fields
    # below are made non-executable on this read copy.
    result["historical_trade_plans"] = deepcopy(result.get("trade_plans") or [])
    result.update(
        cache_state="stale",
        refresh_state="stale_revalidating",
        system_availability="stale_revalidating",
        prewarm_status="enqueued",
        rule_version_state="historical",
    )
    limitations = result.get("refresh_limitations")
    result["refresh_limitations"] = [
        *(limitations if isinstance(limitations, list) else []),
        RULE_CHANGE_MESSAGE,
    ]
    state = result.get("unified_state")
    if isinstance(state, dict):
        state.update(
            permission="no_trade", position_cap="no_trade", instruction=RULE_CHANGE_MESSAGE
        )
    governance = result.get("horizon_governance")
    if isinstance(governance, dict):
        governance.update(position_cap="no_trade", allowed_sides=[])
    decision = result.get("trade_decision")
    if isinstance(decision, dict):
        decision.update(
            status="RULE_VERSION_CHANGED",
            permission="no_trade",
            order_type="NONE",
            order_status="RULE_VERSION_CHANGED",
            position_cap="no_trade",
            recommended_leverage=0,
            planned_leverage=0,
            max_leverage=0,
            leverage_detail={},
            leverage_reason=RULE_CHANGE_MESSAGE,
            levels_active=False,
            entry_zone=[],
            invalidation=None,
            execution_price=None,
            limit_price=None,
            risk_reward={"value": None, "passed": False},
            primary_reason={"code": "RULE_VERSION_CHANGED", "message": RULE_CHANGE_MESSAGE},
        )
    opportunities = result.get("opportunity_decisions")
    for opportunity in opportunities.values() if isinstance(opportunities, dict) else ():
        if isinstance(opportunity, dict):
            historical_plan = deepcopy(opportunity)
            opportunity.update(
                historical_plan=historical_plan,
                status="RULE_VERSION_CHANGED",
                permission="observe",
                position_cap="observe",
                order_type="NONE",
                order_status="RULE_VERSION_CHANGED",
                levels_active=False,
                entry_zone=[],
                invalidation_price=None,
                take_profit_1=None,
                horizon_target=None,
                first_risk_reward=None,
                expected_move_pct=None,
                stop_distance_pct=None,
                risk_reward={"value": None, "passed": False},
                recommended_leverage=0,
                planned_leverage=0,
                max_leverage=0,
                leverage_detail={},
                leverage_reason=RULE_CHANGE_MESSAGE,
                primary_reason={"code": "RULE_VERSION_CHANGED", "message": RULE_CHANGE_MESSAGE},
            )
    for plan in result.get("trade_plans") or []:
        if isinstance(plan, dict):
            plan.update(
                permission="no_trade",
                position_cap="no_trade",
                order_type="NONE",
                levels_active=False,
                entry_logic=RULE_CHANGE_MESSAGE,
                entry_zone=[],
                stop_loss=None,
                take_profit=[],
                position_rule=RULE_CHANGE_MESSAGE,
                execution_price=None,
                limit_price=None,
                risk_reward={"value": None, "passed": False},
                recommended_leverage=0,
                planned_leverage=0,
                max_leverage=0,
                leverage_detail={},
                leverage_reason=RULE_CHANGE_MESSAGE,
            )
    narrative = result.get("narrative")
    if isinstance(narrative, dict):
        narrative["action"] = RULE_CHANGE_MESSAGE
    return result
