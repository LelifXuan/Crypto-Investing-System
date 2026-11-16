"""Normalize old display evidence only; never mutate cached market facts."""

from copy import deepcopy

from app.services.btc_derivatives.context_inputs import read_context_inputs
from app.services.btc_derivatives.market_state_engine import (
    decision_cards,
    withdraw_protection_evidence,
)
from app.services.btc_derivatives.protection_contract import PROTECTION_VERSION
from app.services.btc_derivatives.protection_state import COST_LABELS
from app.services.btc_derivatives.skew_contract import number


def project_cached_cost_state(payload):
    """Withdraw old fixed-threshold ratings without altering cached facts."""
    analysis = payload.get("joint_analysis") or {}
    group = (analysis.get("evidence_groups") or {}).get("hedge_cost") or {}
    metrics = (payload.get("options") or {}).get("metrics") or {}
    regime = analysis.get("protection_cost_regime") or metrics.get("protection_cost_regime") or {}
    observed = number(regime.get("current_put_cost_pct"))
    cost = metrics.get("constant_maturity_protection_cost") or {}
    if observed is None and cost.get("contract_version") == PROTECTION_VERSION:
        observed = number(cost.get("put_protection_cost_pct"))
    if not group and not regime and observed is None:
        return payload, False

    state = (
        "unrated"
        if observed is not None and observed >= 0 and group.get("cost_state") != "data_insufficient"
        else "data_insufficient"
    )
    result = deepcopy(payload)
    analysis = withdraw_protection_evidence(result.get("joint_analysis") or {})
    packet = read_context_inputs(analysis)
    if packet:
        analysis["context_inputs"] = {**packet, "hedge_cost_state": state}
    group = analysis["evidence_groups"]["hedge_cost"]
    if state == "unrated":
        label = COST_LABELS[state]
        group.update(
            cost_state=state,
            signals=[state],
            conclusion=label,
            basis=[label],
            tone="neutral",
            implication="历史比较口径尚未校准，当前报价仅供估算。",
            display_items=[{"label": label, "tone": "neutral", "explanation": ""}],
        )
        for block in analysis.get("inference_blocks", []):
            if block.get("id") == "hedge_cost":
                block.update(
                    conclusion=label,
                    basis=[label],
                    tone="neutral",
                    implication=group["implication"],
                )
    analysis["display_items"] = [
        item
        for value in analysis["evidence_groups"].values()
        for item in value.get("display_items", [])
    ]
    updated_regime = {
        **regime,
        "state": state,
        "label": COST_LABELS[state] if state == "unrated" else "保护成本待确认",
        "current_put_cost_pct": observed if state == "unrated" else None,
        "primary_reason": "历史比较口径尚未校准，暂不评价贵便宜。",
    }
    analysis["protection_cost_regime"] = updated_regime
    result["joint_analysis"] = analysis
    if "options" in result:
        result["options"].setdefault("metrics", {})["protection_cost_regime"] = updated_regime
    result["cards"] = decision_cards(analysis)
    return result, result != payload
