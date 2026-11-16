"""Rebuild read-copy key-level evidence from retained independent inputs."""

from app.services.btc_derivatives.market_state_engine import (
    FUTURES_PRICE_OI_STATES,
    build_key_level_cards,
    build_market_state,
    decision_cards,
)
from app.services.btc_derivatives.max_pain import (
    MAX_PAIN_VERSION,
    max_pain_movement,
    verified_max_pain_history,
)
from app.services.btc_derivatives.option_aggregates import AGGREGATE_VERSION
from app.services.btc_derivatives.options_wall_signal import evaluate_key_levels_axis
from app.services.btc_derivatives.protection_state import cost_state


def rebuild_cached_key_levels(result, *, verified_wall_history=False):
    options = result.setdefault("options", {})
    metrics = options.setdefault("metrics", {})
    analysis = result.get("joint_analysis") or {}
    old_axis = metrics.get("options_wall_signal") or analysis.get("key_levels_axis") or {}
    points = (
        ((options.get("charts") or {}).get("key_levels_history") or {}).get("metadata") or {}
    ).get("points") or []
    points = verified_max_pain_history(points)
    movement = (
        max_pain_movement(points)
        if (options.get("max_pain") or {}).get("status") == "ok"
        else "data_insufficient"
    )
    previous = next(
        (
            point.get("max_pain_strike")
            for point in points
            if point.get("timestamp") == old_axis.get("comparison_timestamp")
            and point.get("source_provider") == old_axis.get("provider")
            and point.get("source_expiry") == options.get("selected_expiry")
        ),
        None,
    )

    def previous_wall(side):
        if not verified_wall_history:
            return old_axis.get(f"{side}_wall_previous")
        return next(
            (
                point.get(f"{side}_wall_strike")
                for point in points
                if point.get("timestamp") == old_axis.get("comparison_timestamp")
                and point.get("source_provider") == old_axis.get("provider")
                and point.get("source_expiry") == options.get("selected_expiry")
            ),
            None,
        )

    codes = {item.get("code") for item in old_axis.get("evidence", [])}
    walls = options.get("walls") or {}
    spot = old_axis.get("spot_price")
    if spot is None:
        spot = (result.get("hedge_context") or {}).get("spot_price")
    selection = result.get("selection") or {}
    axis = evaluate_key_levels_axis(
        spot_price=spot,
        previous_spot_price=old_axis.get("previous_spot_price"),
        call_wall=walls.get("call_wall_strike"),
        previous_call_wall=previous_wall("call"),
        put_wall=walls.get("put_wall_strike"),
        previous_put_wall=previous_wall("put"),
        max_pain=(options.get("max_pain") or {}).get("strike"),
        previous_max_pain=previous,
        data_quality_status=result.get("snapshot_state", "stale"),
        provider=old_axis.get("provider"),
        quality=old_axis.get("quality"),
        stale=result.get("snapshot_state") == "stale",
        rollover="expiry_rollover" in codes,
        provider_changed="provider_changed" in codes,
        oi_context=None if "oi_context_missing" in codes else {"available": True},
        iv_context=None if "iv_context_missing" in codes else {"available": True},
        comparison_basis=old_axis.get("comparison_basis"),
        comparison_timestamp=old_axis.get("comparison_timestamp"),
        comparison_is_same_day=old_axis.get("comparison_is_same_day"),
        selected_expiry=options.get("selected_expiry"),
        source_dte=selection.get("effective_dte"),
    )
    axis["max_pain_contract_version"] = MAX_PAIN_VERSION
    if verified_wall_history:
        axis["option_aggregate_contract_version"] = AGGREGATE_VERSION
    elif old_axis.get("option_aggregate_contract_version"):
        axis["option_aggregate_contract_version"] = old_axis["option_aggregate_contract_version"]
    metrics.update(options_wall_signal=axis, max_pain_movement=movement)
    options["metrics"] = metrics
    result["options"] = options
    groups = analysis.get("evidence_groups") or {}

    def signal(family, allowed):
        return next(
            (value for value in (groups.get(family) or {}).get("signals", []) if value in allowed),
            "data_insufficient",
        )

    rebuilt = build_market_state(
        price_oi_state=signal("futures", FUTURES_PRICE_OI_STATES),
        funding_state=signal("futures", {"positive_hot", "negative_hot", "neutral"}),
        basis_state=signal("futures", {"basis_rising", "basis_falling"}),
        iv_state=signal("options", {"iv_high", "iv_low", "iv_neutral"}),
        skew_state=signal("options", {"put_skew_high", "call_skew_high", "skew_neutral"}),
        hedge_cost_state=cost_state(analysis),
        wall_movement=metrics.get("wall_movement") or {},
        max_pain_movement=movement,
        data_quality_status=result.get("snapshot_state", "stale"),
        options_wall_signal=axis,
        options_direction=analysis.get("options_direction"),
    )
    if analysis:
        result["joint_analysis"] = {**analysis, **rebuilt}
        result["cards"] = decision_cards(result["joint_analysis"])
    updated_cards = build_key_level_cards(
        spot_price=spot,
        call_wall=walls.get("call_wall_strike"),
        put_wall=walls.get("put_wall_strike"),
        max_pain=(options.get("max_pain") or {}).get("strike"),
        maturity_bucket=selection.get("maturity_bucket", "60D"),
        source_expiry=options.get("selected_expiry"),
        source_dte=selection.get("effective_dte"),
        wall_movement=metrics.get("wall_movement") or {},
        max_pain_movement=movement,
    )
    ids = {"call_wall", "put_wall", "max_pain"} if verified_wall_history else {"max_pain"}
    replacements = {card["id"]: card for card in updated_cards if card["id"] in ids}
    options["key_level_cards"] = [
        replacements.get(card.get("id"), card) for card in options.get("key_level_cards", [])
    ]
