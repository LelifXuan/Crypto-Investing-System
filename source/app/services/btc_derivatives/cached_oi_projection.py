"""Quarantine unverifiable legacy OI in read views, never rewrite source facts."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_basis_projection import quarantine_deribit_snapshot
from app.services.btc_derivatives.cached_clock_projection import quarantine_snapshot_clock
from app.services.btc_derivatives.cached_quote_projection import quarantine_perpetual_snapshot
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION
from app.services.btc_derivatives.market_state_engine import build_market_state, decision_cards
from app.services.btc_derivatives.option_iv import quarantine_option_iv
from app.services.btc_derivatives.option_price_contract import quarantine_option_prices
from app.services.btc_derivatives.option_quantity import quarantine_okx_quantity
from app.services.btc_derivatives.protection_state import cost_state
from app.services.btc_derivatives.sources.bybit_catalog import quarantine_cached_currency

LEGACY_OI_REASON = "legacy_oi_unit_unverified"


def quarantine_snapshot_oi(envelope: LiveSnapshotEnvelope) -> LiveSnapshotEnvelope:
    """The caller owns this parsed cache copy; old stored JSON remains intact."""
    envelope = quarantine_okx_quantity(envelope)
    envelope = quarantine_snapshot_clock(
        quarantine_deribit_snapshot(
            quarantine_option_iv(quarantine_cached_currency(quarantine_option_prices(envelope)))
        )
    )
    legacy = [row for row in envelope.perps if row.normalization_version != FUTURES_OI_VERSION]
    if not legacy:
        return quarantine_perpetual_snapshot(envelope)
    for row in legacy:
        row.open_interest_usd = row.open_interest_contracts = None
        row.native_open_interest = row.native_oi_unit = None
        if LEGACY_OI_REASON not in row.quality_notes:
            row.quality_notes.append(LEGACY_OI_REASON)
        if "open_interest_usd" not in row.missing_fields:
            row.missing_fields.append("open_interest_usd")
    envelope.snapshot_state = "stale"
    if LEGACY_OI_REASON not in envelope.missing_reasons:
        envelope.missing_reasons.append(LEGACY_OI_REASON)
    return quarantine_perpetual_snapshot(envelope)


def project_cached_oi(payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Suppress obsolete OI and its conclusions while keeping valid LKG surfaces.

    No live calls, recalculation of option quotes, storage mutations or new clock.
    Only the small structured evidence combiner is run again without an OI vote.
    A poisoned shape still raises into the existing cache-row recovery path.
    """
    futures = payload.get("futures")
    if not futures or futures.get("metrics", {}).get("oi_contract_version") == FUTURES_OI_VERSION:
        return payload, False
    result = deepcopy(payload)
    futures = result["futures"]
    for row in futures.get("rows", []):
        row["open_interest_usd"] = row["oi_change_pct"] = None
    metrics = futures.setdefault("metrics", {})
    metrics.update(
        aggregate_oi_usd=None,
        aggregate_oi_change_pct=None,
        open_interest_distribution={},
        price_oi_regime={"state": "data_insufficient", "label": "持仓口径待更新"},
    )
    # Do not label a quarantined legacy amount as a newly normalized v2 amount.
    quality = {"version": FUTURES_OI_VERSION, "status": LEGACY_OI_REASON}
    result.setdefault("data_quality", {})["futures_oi"] = quality
    for chart in futures.get("charts", {}).values():
        for dataset in chart.get("datasets", []):
            if dataset.get("label") in {"OI", "OI 24h变化"}:
                dataset["data"] = [None] * len(dataset.get("data", []))
        if not any(
            value is not None
            for dataset in chart.get("datasets", [])
            for value in dataset.get("data", [])
        ):
            chart["status"] = "data_insufficient"
            chart["empty_reason"] = "持仓口径待更新"
        chart.setdefault("metadata", {})["futures_oi"] = quality
    analysis = result.get("joint_analysis") or {}
    groups = analysis.get("evidence_groups") or {}

    def signal(family: str, allowed: set[str]) -> str:
        codes = (groups.get(family) or {}).get("signals") or []
        return next((code for code in codes if code in allowed), "data_insufficient")

    rebuilt = build_market_state(
        price_oi_state="data_insufficient",
        funding_state=signal("futures", {"positive_hot", "negative_hot", "neutral"}),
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
    result["snapshot_state"] = "stale"
    return result, True
