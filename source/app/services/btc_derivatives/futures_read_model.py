"""The same futures read model with or without an available option chain."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from typing import Sequence

from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.deribit_basis import (
    verified_deribit_basis,
    verified_deribit_index,
)
from app.services.btc_derivatives.funding_contract import comparable_funding
from app.services.btc_derivatives.futures_metrics import pct_change, unique_futures
from app.services.btc_derivatives.models import FuturesSnapshot
from app.services.btc_derivatives.options_metrics import safe_float
from app.services.btc_derivatives.perpetual_contract import native_oi_retained, reported_oi_currency


def futures_snapshots(perps: Sequence[NormalizedPerpSnapshot]) -> list[FuturesSnapshot]:
    return [
        FuturesSnapshot(
            exchange=row.provider,
            instrument=row.instrument,
            timestamp=(row.provider_timestamp or row.collected_at).isoformat(),
            input_contract_version=row.input_contract_version,
            quote_currency=row.quote_currency,
            oi_currency=row.oi_currency,
            open_interest_quote=row.open_interest_quote,
            volume_24h_quote=row.volume_24h_quote,
            native_open_interest=row.native_open_interest,
            native_oi_unit=row.native_oi_unit,
            mark_price=row.mark_price,
            index_price=row.index_price,
            funding_rate=row.funding_rate,
            funding_period_minutes=row.funding_period_minutes,
            funding_rate_kind=row.funding_rate_kind,
            funding_settlement_at=row.funding_settlement_at,
            funding_contract_version=row.funding_contract_version,
            open_interest_usd=row.open_interest_usd,
            oi_comparison=row.oi_comparison,
            normalization_version=row.normalization_version,
            volume_24h_usd=row.volume_24h_usd,
            expiry=row.expiry,
            basis_pct=row.basis_pct,
            annualized_basis_pct=row.annualized_basis_pct,
            field_timestamps=dict(row.field_timestamps),
            field_sources=dict(row.field_sources),
            field_clock_basis=dict(row.field_clock_basis),
            retained_fields=dict(row.retained_fields),
        )
        for row in perps
    ]


def current_futures(rows: Sequence[FuturesSnapshot]) -> list[FuturesSnapshot]:
    """Old readout values are not inputs to a current aggregate or direction."""
    numeric = {
        "mark_price",
        "index_price",
        "funding_rate",
        "open_interest_usd",
        "volume_24h_usd",
        "basis_pct",
        "annualized_basis_pct",
        "open_interest_quote",
        "volume_24h_quote",
        "native_open_interest",
    }
    return [
        replace(row, **{name: None for name in row.retained_fields if name in numeric})
        for row in rows
    ]


def current_futures_rows(rows: list[dict]) -> list[dict]:
    numeric = {
        "mark_price",
        "index_price",
        "funding_rate",
        "open_interest_usd",
        "volume_24h_usd",
        "basis_pct",
        "annualized_basis_pct",
        "open_interest_quote",
        "volume_24h_quote",
        "native_open_interest",
    }
    result = [
        {
            **row,
            **{field: None for field in row.get("retained_fields", {}) if field in numeric},
        }
        for row in rows
    ]
    for original, row in zip(rows, result, strict=True):
        if reported_oi_currency(row) != "USD":
            row["open_interest_usd"] = None
        if row.get("quote_currency") not in {None, "USD"}:
            row["volume_24h_usd"] = None
        if not comparable_funding(original):
            row["funding_rate"] = None
    return result


def _basis(mark, reference):
    mark, reference = safe_float(mark), safe_float(reference)
    return (
        (mark - reference) / reference if mark is not None and reference and reference > 0 else None
    )


def _annualized(basis, expiry, as_of):
    try:
        dte = (datetime.strptime(expiry, "%Y-%m-%d").date() - as_of).days
    except (ValueError, TypeError):
        return None
    return basis * 365 / dte if basis is not None and dte > 0 else None


def futures_read_rows(
    rows: Sequence[FuturesSnapshot],
    *,
    as_of: date,
    spot_price=None,
) -> tuple[list[dict], list[dict]]:
    output, basis_points = [], []
    for row in unique_futures(rows):
        # Native products require their own reference; an option's underlying
        # may be a forward/model input and cannot become a BTC spot index.
        reference = (
            row.index_price
            if row.exchange
            in {"okx", "bitget", "binance_futures", "bybit", "hyperliquid", "deribit"}
            else row.index_price or spot_price
        )
        basis = row.basis_pct if row.basis_pct is not None else _basis(row.mark_price, reference)
        if row.exchange == "deribit" and not verified_deribit_basis(row):
            basis = None
        annualized = (
            row.annualized_basis_pct
            if row.annualized_basis_pct is not None and basis is not None
            else _annualized(basis, row.expiry, as_of)
        )
        retained = dict(row.retained_fields)
        stale_clocks = [
            retained[name] for name in ("mark_price", "index_price") if name in retained
        ]
        if stale_clocks and basis is not None:
            retained.setdefault("basis_pct", min(stale_clocks))
            if annualized is not None:
                retained.setdefault("annualized_basis_pct", min(stale_clocks))
        clocks, sources = dict(row.field_timestamps), dict(row.field_sources)
        if row.basis_pct is None and basis is not None:
            sources["basis_pct"] = "(mark_price-reference_price)/reference_price"
            if "mark_price" in clocks:
                clocks["basis_pct"] = clocks["mark_price"]
        item = dict(
            exchange=row.exchange,
            instrument=row.instrument,
            timestamp=row.timestamp,
            input_contract_version=row.input_contract_version,
            quote_currency=row.quote_currency,
            oi_currency=row.oi_currency,
            open_interest_quote=row.open_interest_quote,
            volume_24h_quote=row.volume_24h_quote,
            native_open_interest=row.native_open_interest,
            native_oi_unit=row.native_oi_unit,
            mark_price=row.mark_price,
            index_price=row.index_price
            if row.exchange != "deribit" or verified_deribit_index(row)
            else None,
            funding_rate=row.funding_rate,
            funding_period_minutes=row.funding_period_minutes,
            funding_rate_kind=row.funding_rate_kind,
            funding_settlement_at=row.funding_settlement_at,
            funding_contract_version=row.funding_contract_version,
            open_interest_usd=row.open_interest_usd,
            normalization_version=row.normalization_version,
            oi_change_pct=pct_change(row.open_interest_usd, row.open_interest_usd_prev)
            if "open_interest_usd" not in retained
            else None,
            oi_comparison=row.oi_comparison if not native_oi_retained(row) else None,
            volume_24h_usd=row.volume_24h_usd,
            expiry=row.expiry,
            basis_pct=basis,
            annualized_basis_pct=annualized,
            field_timestamps=clocks,
            field_sources=sources,
            field_clock_basis=dict(row.field_clock_basis),
            retained_fields=retained,
        )
        output.append(item)
        if row.expiry and basis is not None and "basis_pct" not in retained:
            basis_points.append(
                dict(expiry=row.expiry, basis_pct=basis, annualized_basis_pct=annualized)
            )
    return output, basis_points
