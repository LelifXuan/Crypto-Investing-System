"""Quarantine unverified IV claims in read copies, retaining independent facts."""

from copy import deepcopy

from app.services.btc_derivatives.cached_skew_projection import project_cached_skew
from app.services.btc_derivatives.option_iv import (
    IV_VERSION,
    LEGACY_IV_REASON,
    verified_iv_history,
)
from app.services.btc_derivatives.skew_contract import number

COST_FIELDS = ("call_protection_cost_pct", "put_protection_cost_pct", "debit_spread_cost_pct")
HISTORY_SERIES = {
    "25D Skew": "skew_25d",
    "Call 保护成本": COST_FIELDS[0],
    "Put 保护成本": COST_FIELDS[1],
    "借记价差成本": COST_FIELDS[2],
}


def has_iv_claims(payload, options):
    metrics = options.get("metrics") or {}
    for row in options.get("chain", []):
        if any((row.get(side) or {}).get("iv") is not None for side in ("call", "put")):
            return True
    scopes = [metrics, *(options.get("maturity_ladder") or [])]
    for scope in scopes:
        skew = scope.get("skew_25d") or {}
        if scope.get("atm_iv") is not None or any(
            skew.get(key) is not None for key in ("put_call_skew", "risk_reversal")
        ):
            return True
        for cost in (scope.get("protection_cost"), scope.get("constant_maturity_protection_cost")):
            if any((cost or {}).get(key) is not None for key in COST_FIELDS):
                return True
    if any(row.get("atm_iv") is not None for row in metrics.get("atm_iv_term", [])):
        return True
    risk = metrics.get("volatility_risk") or {}
    if any(risk.get(key) is not None for key in ("selected_atm_iv", "term_slope")):
        return True
    for direction in (
        metrics.get("options_direction"),
        (payload.get("joint_analysis") or {}).get("options_direction"),
    ):
        if (direction or {}).get("state") in {
            "BALANCED",
            "UPSIDE_DEMAND",
            "DOWNSIDE_PROTECTION",
            "TERM_DIVERGENCE",
        }:
            return True
    groups = (payload.get("joint_analysis") or {}).get("evidence_groups") or {}
    codes = {"iv_high", "iv_low", "iv_neutral", "call_skew_high", "put_skew_high", "skew_neutral"}
    return bool(codes.intersection((groups.get("options") or {}).get("signals", [])))


def project_cached_iv(payload):
    options = payload.get("options") or {}
    quality = (payload.get("data_quality") or {}).get("option_iv") or {}
    current = quality.get("version") == IV_VERSION and quality.get("status") == "verified"
    claims = False if current else has_iv_claims(payload, options)
    legacy = not current and claims
    history_chart = (options.get("charts") or {}).get("options_risk_premium_history") or {}
    points = (history_chart.get("metadata") or {}).get("points") or []
    projected = verified_iv_history(points)
    bad_history = points != projected or any(
        dataset.get("label") in HISTORY_SERIES
        and any(value is not None for value in dataset.get("data", []))
        and len(points) != len(dataset.get("data", []))
        for dataset in history_chart.get("datasets", [])
    )
    if not legacy and not bad_history:
        return payload, False
    result = deepcopy(payload)
    options = result.setdefault("options", {})
    metrics = options.setdefault("metrics", {})

    def clear_cost(cost):
        return {
            **(cost or {}),
            **dict.fromkeys(COST_FIELDS),
            "interpolation_status": "data_insufficient",
            "delta_source": "unavailable",
            "liquidity_status": "unavailable",
        }

    def update_status(chart):
        if not any(
            number(value) is not None
            for dataset in chart.get("datasets", [])
            for value in dataset.get("data", [])
        ):
            chart.update(status="data_insufficient", empty_reason="期权数据待更新。")
            chart.setdefault("metadata", {})["updated_at"] = None

    if legacy:
        for row in options.get("chain", []):
            for side in ("call", "put"):
                if isinstance(row.get(side), dict):
                    row[side]["iv"] = None
        risk = {
            "state": "data_insufficient",
            "label": "波动率待确认",
            "selected_atm_iv": None,
            "term_slope": None,
        }
        regime = {"state": "data_insufficient", "label": "保护成本待评估"}
        metrics.update(atm_iv_term=[], volatility_risk=risk, protection_cost_regime=regime)
        metrics["constant_maturity_protection_cost"] = clear_cost(
            metrics.get("constant_maturity_protection_cost")
        )
        # Force the existing small evidence combiner to withdraw only the
        # now-unverified option direction, with IV/cost votes removed first.
        metrics["skew_25d"] = dict(metrics.get("skew_25d") or {})
        metrics["skew_25d"].pop("contract_version", None)
        for row in options.get("maturity_ladder", []):
            row["atm_iv"] = None
            row["protection_cost"] = clear_cost(row.get("protection_cost"))
            row["skew_25d"] = dict(row.get("skew_25d") or {})
            row["skew_25d"].pop("contract_version", None)
        analysis = result.setdefault("joint_analysis", {})
        groups = analysis.get("evidence_groups") or {}
        for family, codes in (
            ("options", {"iv_high", "iv_low", "iv_neutral"}),
            ("hedge_cost", {"cheap", "expensive", "neutral", "unrated"}),
        ):
            if family in groups:
                groups[family]["signals"] = [
                    value for value in groups[family].get("signals", []) if value not in codes
                ]
        if "hedge_cost" in groups:
            groups["hedge_cost"]["cost_state"] = "data_insufficient"
        analysis.update(
            volatility_risk=risk, protection_cost_regime=regime, skew_state="data_insufficient"
        )
        result.setdefault("hedge_context", {})["iv_state"] = "data_insufficient"
        for area in ("futures", "options"):
            charts = (result.get(area) or {}).get("charts") or {}
            for key in ("term_structure", "strike_surface"):
                chart = charts.get(key)
                if not chart:
                    continue
                for dataset in chart.get("datasets", []):
                    if dataset.get("label") in {"ATM IV", "Call IV", "Put IV"}:
                        dataset["data"] = [None] * len(dataset.get("data", []))
                for point in (chart.get("metadata") or {}).get("points", []):
                    for field in ("atm_iv", "call_iv", "put_iv"):
                        if field in point:
                            point[field] = None
                update_status(chart)
        quality = result.setdefault("data_quality", {})
        quality["option_iv"] = {
            "version": None,
            "required_version": IV_VERSION,
            "status": LEGACY_IV_REASON,
        }
        result, _ = project_cached_skew(result)
    if history_chart:
        chart = result["options"]["charts"]["options_risk_premium_history"]
        chart.setdefault("metadata", {})["points"] = projected
        for dataset in chart.get("datasets", []):
            field = HISTORY_SERIES.get(dataset.get("label"))
            if field:
                dataset["data"] = (
                    [point.get(field) for point in projected]
                    if len(projected) == len(dataset.get("data", []))
                    else [None] * len(dataset.get("data", []))
                )
                dataset.setdefault("style", {})["spanGaps"] = False
        update_status(chart)
    result["snapshot_state"] = "stale"
    return result, True
