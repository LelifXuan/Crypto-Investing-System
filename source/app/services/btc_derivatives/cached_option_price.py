"""Read-only withdrawal of old option conversion and model-reference claims."""

from copy import deepcopy

from app.services.btc_derivatives.cached_protection_projection import project_cached_protection
from app.services.btc_derivatives.cached_skew_projection import project_cached_skew
from app.services.btc_derivatives.market_state_engine import (
    decision_cards,
    withdraw_protection_evidence,
)
from app.services.btc_derivatives.option_price_contract import (
    OPTION_PRICE_VERSION,
    verified_price_history,
)
from app.services.btc_derivatives.skew_contract import number

HISTORY_FIELDS = {
    "Spot": "spot_price",
    "25D Skew": "skew_25d",
    "Call 保护成本": "call_protection_cost_pct",
    "Put 保护成本": "put_protection_cost_pct",
    "借记价差成本": "debit_spread_cost_pct",
}


def project_cached_option_price(payload):
    options = payload.get("options") or {}
    metrics = options.get("metrics") or {}
    quality = payload.get("data_quality") or {}
    chart = (options.get("charts") or {}).get("strike_surface") or {}
    provider = (
        quality.get("primary_option_provider")
        or (metrics.get("skew_25d") or {}).get("provider")
        or (chart.get("metadata") or {}).get("primary_provider")
    )
    claims = any(
        (row.get(name) or {}).get(field) is not None
        for row in options.get("chain", [])
        for name in ("call", "put")
        for field in ("bid", "ask", "mid", "mark")
    ) or bool(metrics.get("atm_iv_term"))
    legacy = (provider in {"deribit", "okx", "bybit"} or claims) and (
        quality.get("option_price") or {}
    ).get("version") != OPTION_PRICE_VERSION
    histories = {}
    for name in ("key_levels_history", "options_risk_premium_history"):
        source = (options.get("charts") or {}).get(name) or {}
        points = (source.get("metadata") or {}).get("points") or []
        projected = verified_price_history(points)
        mismatch = any(
            dataset.get("label") in HISTORY_FIELDS
            and any(value is not None for value in dataset.get("data", []))
            and len(points) != len(dataset.get("data", []))
            for dataset in source.get("datasets", [])
        )
        if points != projected or mismatch:
            histories[name] = projected
    if not legacy and not histories:
        return payload, False
    result = deepcopy(payload)
    options = result.setdefault("options", {})
    metrics = options.setdefault("metrics", {})
    if legacy:
        known_currency = (quality.get("option_currency") or {}).get("currencies") or []
        native_stablecoin = (
            provider == "bybit"
            and len(known_currency) == 1
            and known_currency[0] in {"USDT", "USDC"}
        )
        options["price_currency"] = (
            known_currency[0]
            if native_stablecoin
            else "USD"
            if provider in {"deribit", "okx"}
            else None
        )
        for row in options.get("chain", []):
            for name in ("call", "put"):
                if side := row.get(name):
                    if not native_stablecoin:
                        for field in ("bid", "ask", "mark", "mid"):
                            side[field] = None
                    side["price_currency"] = options["price_currency"]
        result.setdefault("hedge_context", {})["spot_price"] = None
        result["hedge_context"]["iv_state"] = "data_insufficient"
        for scope in [metrics, *options.get("maturity_ladder", [])]:
            skew = scope.get("skew_25d") or {}
            if skew.get("delta_source") != "provider":
                skew.pop("contract_version", None)
                scope["skew_25d"] = skew
            for key in ("protection_cost", "constant_maturity_protection_cost"):
                if isinstance(scope.get(key), dict):
                    scope[key].pop("contract_version", None)
            if "atm_iv" in scope:
                scope["atm_iv"] = None
            for key in ("call_wall_distance_pct", "put_wall_distance_pct"):
                if key in scope:
                    scope[key] = None
        metrics["atm_iv_term"] = []
        risk = {
            "state": "data_insufficient",
            "label": "波动率待确认",
            "selected_atm_iv": None,
            "term_slope": None,
        }
        metrics["volatility_risk"] = risk
        analysis = result.setdefault("joint_analysis", {})
        analysis["volatility_risk"] = risk
        axis = {"status": "data_insufficient", "status_label": "价位确认待补齐"}
        analysis["key_levels_axis"] = axis
        analysis.setdefault("derivatives_axes", {})["key_levels_axis"] = axis
        groups = analysis.get("evidence_groups") or {}
        if "options" in groups:
            groups["options"]["signals"] = [
                value
                for value in groups["options"].get("signals", [])
                if value not in {"iv_high", "iv_low", "iv_neutral"}
            ]
        for card in options.get("key_level_cards", []):
            card["distance_pct"] = None
        for area in ("futures", "options"):
            for target in (result.get(area) or {}).get("charts", {}).values():
                target["annotations"] = [
                    item for item in target.get("annotations", []) if item.get("label") != "Spot"
                ]
                for dataset in target.get("datasets", []):
                    if dataset.get("label") == "ATM IV":
                        dataset["data"] = [None] * len(dataset.get("data", []))
        result, _ = project_cached_skew(result)
        analysis = result.get("joint_analysis") or {}
        missing = {
            "signals": ["data_insufficient"],
            "display_items": [],
            "basis": [],
            "conclusion": "价位确认待补齐",
            "implication": "",
            "tone": "data_insufficient",
            "confidence": "low",
        }
        analysis.setdefault("evidence_groups", {})["key_levels"] = missing
        for block in analysis.get("inference_blocks", []):
            if block.get("id") == "key_levels":
                block.update(
                    {
                        key: missing[key]
                        for key in ("basis", "conclusion", "implication", "tone", "confidence")
                    }
                )
        result["joint_analysis"] = withdraw_protection_evidence(analysis)
        result["cards"] = decision_cards(result["joint_analysis"])
        result, _ = project_cached_protection(result)
        result.setdefault("data_quality", {})["option_price"] = {
            "version": None,
            "required_version": OPTION_PRICE_VERSION,
            "status": "unverified",
        }
    for name, projected in histories.items():
        target = result["options"]["charts"][name]
        target.setdefault("metadata", {})["points"] = projected
        for dataset in target.get("datasets", []):
            if field := HISTORY_FIELDS.get(dataset.get("label")):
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
            target.update(status="data_insufficient", empty_reason="历史等待有效采样。")
            target.setdefault("metadata", {})["updated_at"] = None
    result["snapshot_state"] = "stale"
    return result, True
