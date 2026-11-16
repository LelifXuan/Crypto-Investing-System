"""Withdraw unverified perpetual money/side assumptions from cache read copies."""

from copy import deepcopy
from datetime import datetime

from app.schemas.btc_price_oi import PerpPriceOiWindow
from app.services.btc_derivatives.funding_contract import funding_signal
from app.services.btc_derivatives.futures_metrics import futures_metrics
from app.services.btc_derivatives.market_state_engine import build_market_state, decision_cards
from app.services.btc_derivatives.models import FuturesSnapshot
from app.services.btc_derivatives.perpetual_contract import (
    PERPETUAL_QUOTE_VERSION,
    contract,
    verified_perpetual,
)
from app.services.btc_derivatives.price_oi_pairing import select_price_oi_window
from app.services.btc_derivatives.protection_state import cost_state

LEGACY_QUOTE_REASON = "legacy_perpetual_quote_unverified"


def _legacy(row):
    return contract(row) is not None and not verified_perpetual(row)


def _quarantine(row):
    spec = contract(row)
    if (row.get("provider") or row.get("exchange")) == "hyperliquid":
        # Legacy basis borrowed a USD option-chain underlying for a USDT perp.
        # It is not a valid LKG, even if it carries the old row's timestamp.
        row["basis_pct"] = row["annualized_basis_pct"] = None
    # Old OKX oiUsd with its explicit field source and native clock remains a
    # valid USD LKG readout, independent of a USDT mark. Never relabel another
    # provider's legacy converted amount as USD or reconstruct it in a GET.
    preserve_usd = (
        (row.get("provider") or row.get("exchange")) == "okx"
        and not row.get("expiry")
        and row.get("normalization_version") == "futures-oi.v2"
        and row.get("field_sources", {}).get("open_interest_usd")
        in {"open_interest.oiUsd", "open_interest_usd.oiUsd"}
        and row.get("field_timestamps", {}).get("open_interest_usd")
    )
    if preserve_usd and row.get("open_interest_usd") is not None:
        row.setdefault("retained_fields", {})["open_interest_usd"] = row["field_timestamps"][
            "open_interest_usd"
        ]
    # A legacy price/funding readout is LKG, not proof of this new input contract.
    for field in ("mark_price", "index_price", "funding_rate", "basis_pct", "annualized_basis_pct"):
        if row.get(field) is None:
            continue
        clock = (
            row.get("field_timestamps", {}).get(field)
            or row.get("provider_timestamp")
            or row.get("timestamp")
        )
        if clock:
            row.setdefault("retained_fields", {}).setdefault(field, clock)
        else:
            row[field] = None
    for field in (
        "open_interest_usd",
        "volume_24h_usd",
        "open_interest_quote",
        "volume_24h_quote",
        "native_open_interest",
        "open_interest_contracts",
        "oi_comparison",
        "oi_change_pct",
    ):
        if field == "open_interest_usd" and preserve_usd:
            continue
        row[field] = None
    row["quote_currency"], row["oi_currency"] = spec[1:]


def quarantine_perpetual_snapshot(envelope):
    for index, row in enumerate(envelope.perps):
        if not _legacy(row):
            continue
        values = row.model_dump()
        _quarantine(values)
        values.pop("oi_change_pct", None)
        if LEGACY_QUOTE_REASON not in values["quality_notes"]:
            values["quality_notes"].append(LEGACY_QUOTE_REASON)
        envelope.perps[index] = type(row).model_validate(values)
        envelope.snapshot_state = "stale"
        if LEGACY_QUOTE_REASON not in envelope.missing_reasons:
            envelope.missing_reasons.append(LEGACY_QUOTE_REASON)
    return envelope


def project_cached_quote(payload):
    futures = payload.get("futures") or {}
    if not any(_legacy(row) for row in futures.get("rows", [])):
        return payload, False
    if (
        futures.get("metrics", {}).get("quote_input_status") == LEGACY_QUOTE_REASON
        and futures.get("metrics", {}).get("quote_contract_version") == PERPETUAL_QUOTE_VERSION
    ):
        return payload, True
    result = deepcopy(payload)
    futures = result["futures"]
    for row in futures.get("rows", []):
        if _legacy(row):
            _quarantine(row)
    stats = futures_metrics(
        [
            FuturesSnapshot(
                **{
                    key: value
                    for key, value in row.items()
                    if key in FuturesSnapshot.__dataclass_fields__
                }
            )
            for row in futures.get("rows", [])
        ],
        price_change_pct=None,
    )
    metrics = futures.setdefault("metrics", {})
    for key in (
        "aggregate_oi_usd",
        "aggregate_oi_change_pct",
        "open_interest_distribution",
        "oi_coverage",
        "funding_median",
        "average_funding_rate",
        "funding_dispersion",
        "funding_comparison",
        "funding_contract_version",
    ):
        metrics[key] = stats[key]
    metrics.update(
        quote_contract_version=PERPETUAL_QUOTE_VERSION, quote_input_status=LEGACY_QUOTE_REASON
    )
    chart = futures.get("charts", {}).get("exchange_crowding_snapshot") or {}
    for dataset in chart.get("datasets", []):
        if dataset.get("label") in {"OI", "OI 24h变化", "Funding"}:
            dataset["data"] = [
                None if _legacy(row) else value
                for row, value in zip(
                    futures.get("rows", []), dataset.get("data", []), strict=False
                )
            ]
    # Retain the independently verified named-contract window as a descriptive
    # reading. Its decision_use never authorizes an all-market direction vote.
    window = None
    try:
        candidate = PerpPriceOiWindow.model_validate(futures.get("price_oi"))
        window = select_price_oi_window(
            [candidate],
            as_of=datetime.fromisoformat(payload["data_timestamp"].replace("Z", "+00:00")),
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    if window is None:
        futures["price_oi"] = None
    regime = stats["price_oi_regime"]
    metrics["price_oi_regime"] = regime
    analysis = result.get("joint_analysis") or {}
    groups = analysis.get("evidence_groups") or {}

    def signal(family, allowed):
        return next(
            (code for code in (groups.get(family) or {}).get("signals", []) if code in allowed),
            "data_insufficient",
        )

    rebuilt = build_market_state(
        price_oi_state=regime["state"],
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
    result["snapshot_state"] = "stale"
    return result, True
