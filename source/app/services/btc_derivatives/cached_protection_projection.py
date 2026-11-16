"""Withdraw old cost claims only; prices, IV, skew and walls remain readable."""

from copy import deepcopy

from app.services.btc_derivatives.market_state_engine import (
    decision_cards,
    withdraw_protection_evidence,
)
from app.services.btc_derivatives.protection_contract import (
    COST_FIELDS,
    PROTECTION_VERSION,
    missing_protection,
    verified_protection_history,
)
from app.services.btc_derivatives.skew_contract import number

SERIES = dict(zip(("Call 保护成本", "Put 保护成本", "借记价差成本"), COST_FIELDS, strict=True))


def project_cached_protection(payload):
    options = payload.get("options") or {}
    metrics = options.get("metrics") or {}
    cost = metrics.get("constant_maturity_protection_cost") or {}

    def unverified(value):
        return value.get("contract_version") != PROTECTION_VERSION and any(
            value.get(field) is not None for field in COST_FIELDS
        )

    bad_cost = unverified(cost) or (
        cost.get("contract_version") != PROTECTION_VERSION
        and (
            (metrics.get("protection_cost_regime") or {}).get("state")
            in {"cheap", "neutral", "expensive"}
            or set(
                (
                    ((payload.get("joint_analysis") or {}).get("evidence_groups") or {}).get(
                        "hedge_cost"
                    )
                    or {}
                ).get("signals", [])
            ).intersection({"cheap", "expensive", "iv_high", "iv_neutral"})
        )
    )
    bad_terms = [
        i
        for i, row in enumerate(options.get("maturity_ladder", []))
        if unverified(row.get("protection_cost") or {})
    ]
    chart = (options.get("charts") or {}).get("options_risk_premium_history") or {}
    points = (chart.get("metadata") or {}).get("points") or []
    projected = verified_protection_history(points)
    bad_history = points != projected or any(
        dataset.get("label") in SERIES
        and any(value is not None for value in dataset.get("data", []))
        and len(points) != len(dataset.get("data", []))
        for dataset in chart.get("datasets", [])
    )
    if not bad_cost and not bad_terms and not bad_history:
        return payload, False
    result = deepcopy(payload)
    options = result.setdefault("options", {})
    metrics = options.setdefault("metrics", {})
    if bad_cost:
        metrics["constant_maturity_protection_cost"] = missing_protection(
            "legacy_selection_unverified"
        )
        regime = {"state": "data_insufficient", "label": "保护成本待确认"}
        metrics["protection_cost_regime"] = regime
        analysis = withdraw_protection_evidence(result.get("joint_analysis") or {})
        analysis["protection_cost_regime"] = regime
        result["joint_analysis"] = analysis
        result["cards"] = decision_cards(analysis)
    for i in bad_terms:
        options["maturity_ladder"][i]["protection_cost"] = missing_protection(
            "legacy_selection_unverified"
        )
    if chart:
        target = options["charts"]["options_risk_premium_history"]
        target.setdefault("metadata", {})["points"] = projected
        for dataset in target.get("datasets", []):
            if field := SERIES.get(dataset.get("label")):
                dataset["data"] = (
                    [point.get(field) for point in projected]
                    if len(projected) == len(dataset.get("data", []))
                    else [None] * len(dataset.get("data", []))
                )
                dataset.setdefault("style", {})["spanGaps"] = False
        if not any(
            number(value) is not None
            for dataset in target.get("datasets", [])
            for value in dataset.get("data", [])
        ):
            target.update(status="data_insufficient", empty_reason="保护成本历史仍在积累中。")
            target.setdefault("metadata", {})["updated_at"] = None
    result["snapshot_state"] = "stale"
    return result, True
