"""Withdraw an unverified Deribit reference on read copies, never rewrite facts."""

from copy import deepcopy

from app.services.btc_derivatives.deribit_basis import (
    DERIBIT_INPUT_VERSION,
    verified_deribit_basis,
)
from app.services.btc_derivatives.futures_metrics import futures_metrics
from app.services.btc_derivatives.futures_oi import deribit_product
from app.services.btc_derivatives.market_state_engine import build_market_state, decision_cards
from app.services.btc_derivatives.models import FuturesSnapshot
from app.services.btc_derivatives.perpetual_contract import get
from app.services.btc_derivatives.protection_state import cost_state

LEGACY_BASIS_REASON = "legacy_deribit_index_unverified"
PROJECTION_VERSION = "deribit-index-read.v1"


def _product(row):
    name = get(row, "instrument")
    quote = get(row, "quote_currency")
    if quote is None and isinstance(name, str):
        quote = name.split("-", 1)[0].removeprefix("BTC_") if name.startswith("BTC_") else "USD"
    return deribit_product(name, "BTC", quote)


def _legacy(row):
    return (
        (get(row, "provider") or get(row, "exchange")) == "deribit"
        and any(
            get(row, field) is not None
            for field in (
                "mark_price",
                "index_price",
                "open_interest_usd",
                "open_interest_quote",
                "native_open_interest",
                "funding_rate",
                "basis_pct",
                "annualized_basis_pct",
            )
        )
        and (
            get(row, "input_contract_version") != DERIBIT_INPUT_VERSION
            or not _product(row)
            or get(row, "basis_pct") is not None
            and not verified_deribit_basis(row)
        )
    )


def _withdraw(row):
    row["basis_pct"] = row["annualized_basis_pct"] = row["index_price"] = None
    # Legacy linear BTC × USDC/USDT mark amounts were wrongly called USD.
    # Original BTC quantity/price can remain; this read never converts money.
    spec = _product(row)
    if spec is None:
        for field in (
            "mark_price",
            "funding_rate",
            "native_open_interest",
            "open_interest_contracts",
            "open_interest_usd",
            "open_interest_quote",
            "volume_24h_usd",
            "volume_24h_quote",
            "oi_comparison",
            "oi_change_pct",
        ):
            row[field] = None
    elif spec[0] != "USD":
        row["open_interest_usd"] = None
        row["open_interest_quote"] = None
        row["quote_currency"] = row["oi_currency"] = spec[0]
        if row.get("native_oi_unit") != spec[1]:
            row["native_open_interest"] = None
    return row


def quarantine_deribit_snapshot(envelope):
    for index, row in enumerate(envelope.perps):
        if not _legacy(row):
            continue
        values = _withdraw(row.model_dump())
        if LEGACY_BASIS_REASON not in values["quality_notes"]:
            values["quality_notes"].append(LEGACY_BASIS_REASON)
        envelope.perps[index] = type(row).model_validate(values)
        envelope.snapshot_state = "stale"
        if LEGACY_BASIS_REASON not in envelope.missing_reasons:
            envelope.missing_reasons.append(LEGACY_BASIS_REASON)
    return envelope


def project_cached_basis(payload):
    futures = payload.get("futures") or {}
    if futures.get("metrics", {}).get("index_projection_version") == PROJECTION_VERSION:
        return payload, True
    legacy = [row for row in futures.get("rows", []) if _legacy(row)]
    if not legacy:
        return payload, False
    invalid_indices = {i for i, row in enumerate(futures.get("rows", [])) if _legacy(row)}
    money_indices = {
        i
        for i in invalid_indices
        if not _product(futures["rows"][i]) or _product(futures["rows"][i])[0] != "USD"
    }
    result = deepcopy(payload)
    futures = result["futures"]
    affected = {row.get("expiry") for row in legacy if row.get("expiry")}
    for row in futures.get("rows", []):
        if _legacy(row):
            _withdraw(row)
    futures.setdefault("metrics", {})["index_projection_version"] = PROJECTION_VERSION
    if money_indices:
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
        for key in (
            "aggregate_oi_usd",
            "aggregate_oi_change_pct",
            "open_interest_distribution",
            "oi_coverage",
            "price_oi_regime",
        ):
            futures["metrics"][key] = stats[key]
    for name, chart in (futures.get("charts") or {}).items():
        for dataset in chart.get("datasets", []):
            if dataset.get("label") in {"OI", "OI 24h变化"} and money_indices:
                dataset["data"] = [
                    None if i in money_indices else value
                    for i, value in enumerate(dataset.get("data", []))
                ]
            if dataset.get("label") not in {"Basis", "年化 Basis"}:
                continue
            if name == "term_structure":
                dataset["data"] = [
                    None if label in affected else value
                    for label, value in zip(
                        chart.get("labels", []), dataset.get("data", []), strict=False
                    )
                ]
            else:
                dataset["data"] = [
                    None if i in invalid_indices else value
                    for i, value in enumerate(dataset.get("data", []))
                ]
        if not any(v is not None for d in chart.get("datasets", []) for v in d.get("data", [])):
            chart["status"] = "data_insufficient"
        chart.setdefault("metadata", {})["index_projection_version"] = PROJECTION_VERSION
    analysis = result.get("joint_analysis") or {}
    groups = analysis.get("evidence_groups") or {}

    def signal(family, allowed):
        return next(
            (s for s in (groups.get(family) or {}).get("signals", []) if s in allowed),
            "data_insufficient",
        )

    # Withdraw only the unsupported basis vote. The existing combiner retains
    # other verified families and its frozen rules; no new direction is inferred.
    rebuilt = build_market_state(
        price_oi_state="data_insufficient"
        if money_indices
        else signal(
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
        basis_state="data_insufficient",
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
    result.setdefault("data_quality", {})["deribit_index"] = {
        "version": PROJECTION_VERSION,
        "status": LEGACY_BASIS_REASON,
    }
    result["snapshot_state"] = "stale"
    return result, True
