"""Remove unverified cross-period funding aggregates from legacy read copies."""

from copy import deepcopy

from app.services.btc_derivatives.funding_contract import (
    FUNDING_VERSION,
    comparable_funding,
    funding_metrics,
    funding_signal,
)
from app.services.btc_derivatives.market_state_engine import build_market_state, decision_cards
from app.services.btc_derivatives.protection_state import cost_state
from app.services.indicator_judgement import build_indicator_judgement


def project_cached_funding(payload: dict) -> tuple[dict, bool]:
    futures = payload.get("futures")
    if not futures or futures.get("metrics", {}).get("funding_contract_version") == FUNDING_VERSION:
        return payload, False
    result = deepcopy(payload)
    futures = result["futures"]
    rows = futures.get("rows") or []
    stats = funding_metrics(rows)
    futures.setdefault("metrics", {}).update(stats)
    quality = {"version": FUNDING_VERSION, **stats["funding_comparison"]}
    result.setdefault("data_quality", {})["funding"] = quality
    chart = (futures.get("charts") or {}).get("exchange_crowding_snapshot") or {}
    for dataset in chart.get("datasets", []):
        if dataset.get("label") == "Funding":
            dataset["data"] = [
                row.get("funding_rate") if comparable_funding(row) else None for row in rows
            ]
            chart.setdefault("metadata", {})["funding_comparison"] = quality
    analysis = result.get("joint_analysis") or {}
    groups = analysis.get("evidence_groups") or {}

    def signal(family, allowed):
        codes = (groups.get(family) or {}).get("signals") or []
        return next((code for code in codes if code in allowed), "data_insufficient")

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
        funding_state=funding_signal(stats),
        basis_state=signal("futures", {"basis_rising", "basis_falling"}),
        iv_state=signal("options", {"iv_high", "iv_neutral"}),
        skew_state=signal("options", {"call_skew_high", "put_skew_high", "skew_neutral"}),
        hedge_cost_state=cost_state(analysis),
        wall_movement=analysis.get("wall_movement") or {},
        max_pain_movement=analysis.get("max_pain_movement") or "data_insufficient",
        data_quality_status="stale",
        options_wall_signal=analysis.get("key_levels_axis"),
        options_direction=analysis.get("options_direction")
        or (analysis.get("derivatives_axes") or {}).get("options_direction"),
    )
    result["joint_analysis"] = {**analysis, **rebuilt}
    result["cards"] = decision_cards(rebuilt)
    judgements = result.get("indicator_judgements") or []
    for index, item in enumerate(judgements):
        if item.get("indicator_key") == "funding_rate":
            judgements[index] = build_indicator_judgement(
                {
                    "indicator_key": "funding_rate",
                    "signal_state": funding_signal(stats),
                    "value_num": stats["funding_median"],
                    "comment": "8h 本期费率",
                },
                timeframe=item.get("timeframe") or "current",
                freshness="stale",
                source_ref=item.get("source_ref") or "btc_derivatives.futures.funding",
            )
    result["snapshot_state"] = "stale"
    return result, True
