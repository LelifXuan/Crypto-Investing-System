"""Withdraw unverifiable payout claims in a read copy, without altering facts."""

from copy import deepcopy

from app.services.btc_derivatives.cached_key_levels import rebuild_cached_key_levels
from app.services.btc_derivatives.max_pain import (
    MAX_PAIN_VERSION,
    verified_max_pain_history,
)


def project_cached_max_pain(payload):
    result = deepcopy(payload)
    options = result.get("options") or {}
    pain = options.get("max_pain") or {}
    card_claim = any(
        card.get("id") == "max_pain" and card.get("value") is not None
        for card in options.get("key_level_cards", [])
    )
    annotation_claim = any(
        item.get("label") == "Max Pain"
        for chart in (options.get("charts") or {}).values()
        for item in chart.get("annotations", [])
    )
    legacy = pain.get("contract_version") != MAX_PAIN_VERSION and (
        pain.get("strike") is not None
        or bool(pain.get("payout_curve"))
        or card_claim
        or annotation_claim
    )
    needs_refresh = bool(legacy)
    if legacy:
        options["max_pain"] = {
            "strike": None,
            "total_payout": None,
            "payout_curve": [],
            "status": "data_insufficient",
            "reason": "unverified_oi_coverage",
            "required_version": MAX_PAIN_VERSION,
        }
    for row in options.get("maturity_ladder", []):
        if (row.get("max_pain_evidence") or {}).get(
            "contract_version"
        ) != MAX_PAIN_VERSION and row.get("max_pain") is not None:
            row["max_pain"] = None
            row["data_status"] = "partial"
            row["max_pain_evidence"] = {
                "status": "data_insufficient",
                "reason": "unverified_oi_coverage",
                "required_version": MAX_PAIN_VERSION,
            }
            needs_refresh = True
    history_changed = False
    for chart in (options.get("charts") or {}).values():
        changed_chart = False
        points = (chart.get("metadata") or {}).get("points") or []
        projected = verified_max_pain_history(points)
        if projected != points:
            chart["metadata"]["points"] = projected
            history_changed = True
        for dataset in chart.get("datasets", []):
            if dataset.get("label") == "Max Pain":
                values = (
                    [point.get("max_pain_strike") for point in projected]
                    if len(projected) == len(dataset.get("data", []))
                    else [None] * len(dataset.get("data", []))
                )
                if values != dataset.get("data", []):
                    history_changed = True
                    changed_chart = True
                    dataset["data"] = values
                    dataset.setdefault("style", {})["spanGaps"] = False
        if legacy:
            chart["annotations"] = [
                item for item in chart.get("annotations", []) if item.get("label") != "Max Pain"
            ]
        if changed_chart and not any(
            value is not None
            for dataset in chart.get("datasets", [])
            for value in dataset.get("data", [])
        ):
            chart.update(status="data_insufficient", empty_reason="历史等待有效采样。")
            chart.setdefault("metadata", {})["updated_at"] = None
    analysis = result.get("joint_analysis") or {}
    metrics = options.get("metrics") or {}
    old_axis = metrics.get("options_wall_signal") or analysis.get("key_levels_axis") or {}
    old_level = (old_axis.get("levels") or {}).get("max_pain") or {}
    axis_unverified = old_axis.get("max_pain_contract_version") != MAX_PAIN_VERSION and (
        any(
            value is not None
            for value in (
                old_level.get("value"),
                old_level.get("previous_value"),
                old_axis.get("max_pain_today"),
                old_axis.get("max_pain_previous"),
            )
        )
        or any(
            item.get("code") == "max_pain" and item.get("signal") != "data_insufficient"
            for item in old_axis.get("evidence", [])
        )
        or any(
            value not in {None, "data_insufficient"}
            for value in (metrics.get("max_pain_movement"), analysis.get("max_pain_movement"))
        )
    )
    if legacy or history_changed or axis_unverified:
        rebuild_cached_key_levels(result)
    if needs_refresh:
        result["snapshot_state"] = "stale"
    return (result if result != payload else payload), needs_refresh
