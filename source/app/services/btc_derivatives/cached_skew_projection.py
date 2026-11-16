"""Withdraw legacy 25D claims without fetching or modifying stored snapshots."""

from copy import deepcopy

from app.services.btc_derivatives.market_state_engine import build_market_state, decision_cards
from app.services.btc_derivatives.protection_state import cost_state
from app.services.btc_derivatives.service import _options_direction
from app.services.btc_derivatives.skew_contract import SKEW_VERSION, number, verified_skew_history


def project_cached_skew(payload):
    options = payload.get("options") or {}
    metrics = options.get("metrics") or {}
    scopes = [
        metrics.get("skew_25d"),
        *(row.get("skew_25d") for row in options.get("maturity_ladder", [])),
    ]
    legacy = any(
        isinstance(scope, dict) and scope.get("contract_version") != SKEW_VERSION
        for scope in scopes
    )
    chart = (options.get("charts") or {}).get("options_risk_premium_history") or {}
    points = (chart.get("metadata") or {}).get("points") or []
    projected = verified_skew_history(points)
    bad_history = projected != points or any(
        dataset.get("label") == "25D Skew"
        and any(value is not None for value in dataset.get("data", []))
        and (not points or len(points) != len(dataset.get("data", [])))
        for dataset in chart.get("datasets", [])
    )
    if not legacy and not bad_history:
        return payload, False
    result = deepcopy(payload)
    options = result.setdefault("options", {})
    metrics = options.setdefault("metrics", {})

    def withdraw(scope):
        if not isinstance(scope, dict) or scope.get("contract_version") == SKEW_VERSION:
            return scope
        return {
            "status": "data_insufficient",
            "put_call_skew": None,
            "risk_reversal": None,
            "delta_source": "unavailable",
            "delta_band": "outside_band",
            "fallback_sides": [],
            "reason": "legacy_25d_scope_unverified",
        }

    if legacy:
        if "skew_25d" in metrics:
            metrics["skew_25d"] = withdraw(metrics["skew_25d"])
        for row in options.get("maturity_ladder", []):
            row["skew_25d"] = withdraw(row.get("skew_25d"))
            if (row.get("skew_25d") or {}).get("status") != "ok":
                row["data_status"] = "partial"
        direction = _options_direction(options.get("maturity_ladder", []))
        metrics["options_direction"] = direction
        analysis = result.get("joint_analysis") or {}
        groups = analysis.get("evidence_groups") or {}

        def signal(family, allowed):
            return next(
                (
                    value
                    for value in (groups.get(family) or {}).get("signals", [])
                    if value in allowed
                ),
                "data_insufficient",
            )

        skew = metrics.get("skew_25d") or {}
        value = skew.get("put_call_skew") if skew.get("status") == "ok" else None
        rebuilt = build_market_state(
            price_oi_state=signal(
                "futures",
                {
                    "flat",
                    "flat_oi_up",
                    "flat_oi_down",
                    "price_up_oi_up",
                    "price_up_oi_down",
                    "price_down_oi_up",
                    "price_down_oi_down",
                },
            ),
            funding_state=signal("futures", {"positive_hot", "negative_hot", "neutral"}),
            basis_state=signal("futures", {"basis_rising", "basis_falling"}),
            iv_state=signal("options", {"iv_high", "iv_low", "iv_neutral"}),
            skew_state="put_skew_high"
            if value is not None and value >= 0.03
            else "call_skew_high"
            if value is not None and value <= -0.03
            else "skew_neutral"
            if value is not None
            else "data_insufficient",
            hedge_cost_state=cost_state(analysis),
            wall_movement=analysis.get("wall_movement") or {},
            max_pain_movement=analysis.get("max_pain_movement") or "data_insufficient",
            data_quality_status="stale",
            options_wall_signal=analysis.get("key_levels_axis"),
            options_direction=direction,
        )
        result["joint_analysis"] = {**analysis, **rebuilt, "options_direction": direction}
        result["cards"] = decision_cards(rebuilt)
        result.setdefault("data_quality", {}).setdefault("greeks_coverage", {})[
            "effective_delta_source"
        ] = skew.get("delta_source", "unavailable")
    if chart:
        target = options["charts"]["options_risk_premium_history"]
        target.setdefault("metadata", {})["points"] = projected
        for dataset in target.get("datasets", []):
            if dataset.get("label") == "25D Skew":
                dataset.setdefault("style", {})["spanGaps"] = False
                dataset["data"] = (
                    [row.get("skew_25d") for row in projected]
                    if len(projected) == len(dataset.get("data", []))
                    else [None] * len(dataset.get("data", []))
                )
        if not any(
            number(value) is not None
            for dataset in target.get("datasets", [])
            for value in dataset.get("data", [])
        ):
            target.update(status="data_insufficient", empty_reason="真实25D历史仍在积累中。")
    result["snapshot_state"] = "stale"
    return result, True
