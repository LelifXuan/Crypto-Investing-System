"""Withdraw unverified OKX quantities in read copies; retain independent prices/IV."""

from copy import deepcopy

from app.services.btc_derivatives.market_state_engine import (
    FUTURES_PRICE_OI_STATES,
    build_market_state,
    decision_cards,
)
from app.services.btc_derivatives.option_quantity import QUANTITY_VERSION, verified_quantity_history
from app.services.btc_derivatives.protection_state import cost_state

SERIES = {
    "Call Wall": "call_wall_strike",
    "Put Wall": "put_wall_strike",
    "Max Pain": "max_pain_strike",
    "Put/Call OI": "put_call_oi_ratio",
    "Put/Call Volume": "put_call_volume_ratio",
}


def project_cached_option_quantity(payload):
    options, quality = payload.get("options") or {}, payload.get("data_quality") or {}
    provider = quality.get("primary_option_provider") or (
        ((options.get("charts") or {}).get("strike_surface") or {}).get("metadata") or {}
    ).get("primary_provider")
    legacy = (
        provider == "okx"
        and (quality.get("option_quantity") or {}).get("version") != QUANTITY_VERSION
    )
    histories = {}
    for name in ("key_levels_history", "options_risk_premium_history"):
        chart = (options.get("charts") or {}).get(name) or {}
        points = (chart.get("metadata") or {}).get("points") or []
        projected = verified_quantity_history(points, provider=provider)
        mismatch = provider == "okx" and any(
            dataset.get("label") in SERIES
            and any(value is not None for value in dataset.get("data", []))
            and len(points) != len(dataset.get("data", []))
            for dataset in chart.get("datasets", [])
        )
        if projected != points or legacy or mismatch:
            histories[name] = projected
    if not legacy and not histories:
        return payload, False
    result = deepcopy(payload)
    options = result.setdefault("options", {})
    metrics = options.setdefault("metrics", {})
    if legacy:
        for row in options.get("chain", []):
            for side in ("call", "put"):
                if row.get(side):
                    row[side].update(open_interest=None, volume_24h=None, quantity=None)
        for row in options.get("maturity_ladder", []):
            for key in (
                "call_wall",
                "put_wall",
                "max_pain",
                "call_wall_oi",
                "put_wall_oi",
                "call_wall_concentration",
                "put_wall_concentration",
                "total_oi",
                "term_oi_share",
                "call_wall_distance_pct",
                "put_wall_distance_pct",
            ):
                row[key] = None
            row.update(data_status="partial", put_call_ratios={}, wall_movement={})
            row.pop("wall_quality", None)
            cost = row.get("protection_cost") or {}
            cost.update(put_liquidity_status="unavailable", liquidity_status="unavailable")
            for leg in (cost.get("selection") or {}).values():
                leg["liquidity_status"] = "unavailable"
        for key in ("walls", "max_pain"):
            options[key] = {"status": "data_insufficient"}
        options["key_level_cards"] = []
        axis = {"status": "data_insufficient", "status_label": "价位确认待补齐"}
        metrics.update(
            put_call_ratios={},
            options_wall_signal=axis,
            wall_movement={},
            max_pain_movement="data_insufficient",
        )
        for chart in (options.get("charts") or {}).values():
            for dataset in chart.get("datasets", []):
                if dataset.get("label") in {"Call OI", "Put OI"}:
                    dataset["data"] = [None] * len(dataset.get("data", []))
            chart["annotations"] = [
                item
                for item in chart.get("annotations", [])
                if item.get("label") not in {"Call Wall", "Put Wall", "Max Pain"}
            ]
        # Recombine the existing evidence codes without a stale wall contribution.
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

        rebuilt = build_market_state(
            price_oi_state=signal("futures", FUTURES_PRICE_OI_STATES),
            funding_state=signal("futures", {"positive_hot", "negative_hot", "neutral"}),
            basis_state=signal("futures", {"basis_rising", "basis_falling"}),
            iv_state=signal("options", {"iv_high", "iv_low", "iv_neutral"}),
            skew_state=signal("options", {"put_skew_high", "call_skew_high", "skew_neutral"}),
            hedge_cost_state=cost_state(analysis),
            wall_movement={},
            max_pain_movement="data_insufficient",
            data_quality_status="stale",
            options_wall_signal=axis,
            options_direction=analysis.get("options_direction"),
        )
        result["joint_analysis"] = {**analysis, **rebuilt}
        result["cards"] = decision_cards(result["joint_analysis"])
        result.setdefault("data_quality", {})["option_quantity"] = {
            "version": None,
            "required_version": QUANTITY_VERSION,
            "status": "unverified",
            "currency": "BTC",
        }
    for name, points in histories.items():
        chart = (options.get("charts") or {}).get(name)
        if not chart:
            continue
        chart.setdefault("metadata", {})["points"] = points
        for dataset in chart.get("datasets", []):
            if field := SERIES.get(dataset.get("label")):
                dataset["data"] = (
                    [point.get(field) for point in points]
                    if len(points) == len(dataset.get("data", []))
                    else [None] * len(dataset.get("data", []))
                )
                dataset.setdefault("style", {})["spanGaps"] = False
    for chart in (options.get("charts") or {}).values():
        if not any(
            value is not None
            for dataset in chart.get("datasets", [])
            for value in dataset.get("data", [])
        ):
            chart.update(status="data_insufficient", empty_reason="历史等待有效采样。")
            chart.setdefault("metadata", {})["updated_at"] = None
    result["snapshot_state"] = "stale"
    return result, True
