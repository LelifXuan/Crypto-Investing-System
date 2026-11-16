"""Withdraw incomplete-denominator claims from published read copies only."""

from copy import deepcopy

from app.services.btc_derivatives.cached_key_levels import rebuild_cached_key_levels
from app.services.btc_derivatives.option_aggregates import (
    AGGREGATE_VERSION,
    aggregate_movement,
    verified_aggregate_history,
)

RATIO_FIELDS = (
    "call_oi",
    "put_oi",
    "total_oi",
    "put_call_oi_ratio",
    "call_volume_24h",
    "put_volume_24h",
    "put_call_volume_ratio",
)
WALL_FIELDS = tuple(
    f"{side}_wall{suffix}"
    for side in ("call", "put")
    for suffix in ("_strike", "_oi", "_concentration")
)
LADDER_FIELDS = (
    "call_wall",
    "put_wall",
    "call_wall_oi",
    "put_wall_oi",
    "call_wall_concentration",
    "put_wall_concentration",
    "call_wall_distance_pct",
    "put_wall_distance_pct",
    "total_oi",
    "term_oi_share",
)
SERIES = {
    "Call Wall": "call_wall_strike",
    "Put Wall": "put_wall_strike",
    "Put/Call OI": "put_call_oi_ratio",
    "Put/Call Volume": "put_call_volume_ratio",
}


def project_cached_option_aggregates(payload):
    result = deepcopy(payload)
    options = result.get("options") or {}
    metrics = options.get("metrics") or {}
    ratios = metrics.get("put_call_ratios") or {}
    walls = options.get("walls") or {}
    old_axis = (
        metrics.get("options_wall_signal")
        or (result.get("joint_analysis") or {}).get("key_levels_axis")
        or {}
    )
    legacy_ratios = ratios.get("contract_version") != AGGREGATE_VERSION and any(
        ratios.get(field) is not None for field in RATIO_FIELDS
    )
    legacy_walls = walls.get("contract_version") != AGGREGATE_VERSION and (
        any(walls.get(field) is not None for field in WALL_FIELDS)
        or any(
            card.get("id") in {"call_wall", "put_wall"} and card.get("value") is not None
            for card in options.get("key_level_cards", [])
        )
        or any(
            item.get("label") in {"Call Wall", "Put Wall"}
            for chart in (options.get("charts") or {}).values()
            for item in chart.get("annotations", [])
        )
    )
    needs_refresh = bool(legacy_ratios or legacy_walls)
    if legacy_ratios:
        metrics["put_call_ratios"] = {
            **{field: None for field in RATIO_FIELDS},
            "required_version": AGGREGATE_VERSION,
        }
    if legacy_walls:
        options["walls"] = {
            **{field: None for field in WALL_FIELDS},
            "status": "data_insufficient",
            "required_version": AGGREGATE_VERSION,
        }
    ladder = options.get("maturity_ladder", [])
    for row in ladder:
        if row.get("oi_aggregate_contract_version") != AGGREGATE_VERSION and (
            any(row.get(field) is not None for field in LADDER_FIELDS)
            or any(
                (row.get("put_call_ratios") or {}).get(field) is not None for field in RATIO_FIELDS
            )
        ):
            row.update({field: None for field in LADDER_FIELDS})
            row.update(data_status="partial", put_call_ratios={}, wall_movement={})
            row["required_oi_aggregate_version"] = AGGREGATE_VERSION
            needs_refresh = True
    if not all(
        row.get("oi_aggregate_contract_version") == AGGREGATE_VERSION
        and row.get("total_oi") is not None
        for row in ladder
    ):
        for row in ladder:
            if row.get("term_oi_share") is not None:
                row["term_oi_share"] = None
    history_changed = False
    for chart in (options.get("charts") or {}).values():
        points = (chart.get("metadata") or {}).get("points") or []
        projected = verified_aggregate_history(points)
        if points != projected:
            chart["metadata"]["points"] = projected
            history_changed = True
        changed_chart = False
        for dataset in chart.get("datasets", []):
            field = SERIES.get(dataset.get("label"))
            if not field:
                continue
            values = (
                [point.get(field) for point in projected]
                if len(projected) == len(dataset.get("data", []))
                else [None] * len(dataset.get("data", []))
            )
            if values != dataset.get("data", []):
                dataset["data"] = values
                dataset.setdefault("style", {})["spanGaps"] = False
                changed_chart = history_changed = True
        if legacy_walls:
            chart["annotations"] = [
                item
                for item in chart.get("annotations", [])
                if item.get("label") not in {"Call Wall", "Put Wall"}
            ]
        if changed_chart and not any(
            value is not None
            for dataset in chart.get("datasets", [])
            for value in dataset.get("data", [])
        ):
            chart.update(status="data_insufficient", empty_reason="历史等待有效采样。")
            chart.setdefault("metadata", {})["updated_at"] = None
    prior_movement = (
        metrics.get("wall_movement")
        or (result.get("joint_analysis") or {}).get("wall_movement")
        or {}
    )
    axis_unverified = old_axis.get("option_aggregate_contract_version") != AGGREGATE_VERSION and (
        any(
            old_axis.get(field) is not None
            for field in (
                "call_wall_today",
                "call_wall_previous",
                "put_wall_today",
                "put_wall_previous",
            )
        )
        or any(
            item.get("code") in {"call_wall", "put_wall"}
            and item.get("signal") != "data_insufficient"
            for item in old_axis.get("evidence", [])
        )
        or any(value not in {None, "data_insufficient"} for value in prior_movement.values())
    )
    if legacy_walls or history_changed or axis_unverified:
        provider = (result.get("data_quality") or {}).get(
            "primary_option_provider"
        ) or old_axis.get("provider")
        expiry = options.get("selected_expiry")
        key_chart = (options.get("charts") or {}).get("key_levels_history") or {}
        points = (key_chart.get("metadata") or {}).get("points") or []
        metrics["wall_movement"] = {
            f"{side}_wall": aggregate_movement(
                points,
                f"{side}_wall_strike",
                current=(options.get("walls") or {}).get(f"{side}_wall_strike"),
                provider=provider,
                expiry=expiry,
            )
            for side in ("call", "put")
        }
        options["metrics"] = metrics
        result["options"] = options
        rebuild_cached_key_levels(result, verified_wall_history=True)
    elif legacy_ratios:
        options["metrics"] = metrics
        result["options"] = options
    if needs_refresh:
        result["snapshot_state"] = "stale"
    return (result if result != payload else payload), needs_refresh
