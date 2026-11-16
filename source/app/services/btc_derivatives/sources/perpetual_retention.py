"""Bounded, per-contract last-known-good read views, separate from observations.

Price/index and native/USD OI are atomic groups. Filling an individual member
could manufacture a new conversion/basis from different observation clocks.
Retained values never become fresh just because another provider succeeded.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from app.schemas.btc_derivatives import FuturesRow
from app.schemas.btc_derivatives_sources import NormalizedPerpSnapshot
from app.services.btc_derivatives.deribit_basis import verified_deribit_basis
from app.services.btc_derivatives.funding_contract import FUNDING_FIELDS
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION, amount, price
from app.services.btc_derivatives.perpetual_contract import (
    contract,
    native_oi_retained,
    reported_oi_currency,
    verified_perpetual,
)

GROUPS = (
    ("mark_price", ("mark_price", "index_price", "basis_pct", "annualized_basis_pct")),
    (
        "open_interest_usd",
        (
            "open_interest_usd",
            "open_interest_contracts",
            "native_open_interest",
            "native_oi_unit",
            "normalization_version",
            "conversion",
        ),
    ),
    ("funding_rate", FUNDING_FIELDS),
    ("volume_24h_usd", ("volume_24h_usd",)),
)


def _groups(row):
    if row.provider == "deribit":
        # A retained basis is an OLD paired tuple. Keep a fresh standalone mark
        # while restoring the original index/basis together, never recompute it.
        return (
            ("mark_price", ("mark_price",)),
            ("basis_pct", ("index_price", "basis_pct", "annualized_basis_pct")),
            *GROUPS[1:],
        )
    if contract(row) is None:
        return GROUPS
    # Native quantity and derived notional have independent clocks. Keeping an
    # older valid notional must not replace a newly observed native quantity.
    return (
        GROUPS[0],
        (
            "native_open_interest",
            (
                "native_open_interest",
                "native_oi_unit",
                "open_interest_contracts",
                "normalization_version",
            ),
        ),
        ("open_interest_usd", ("open_interest_usd",))
        if reported_oi_currency(row) == "USD"
        else ("open_interest_quote", ("open_interest_quote",)),
        GROUPS[2],
        ("volume_24h_quote", ("volume_24h_quote",)),
    )


def usable_perpetual(row, *, fresh=False):
    fields = (
        ("mark_price", "native_open_interest", "open_interest_quote", "open_interest_usd")
        if contract(row) is not None
        else ("mark_price", "open_interest_usd")
    )
    return any(
        _usable(row, field) and (not fresh or field not in row.retained_fields) for field in fields
    )


def _identity(row):
    return row.provider.casefold(), row.instrument.upper(), row.instrument_type, row.expiry


def _clock(row: NormalizedPerpSnapshot, field: str) -> datetime:
    # Unknown native clocks remain unknown in field_timestamps. The receipt
    # clock can bound retention without being relabeled a source observation.
    native = row.field_timestamps.get(field)
    legacy_native = row.provider_timestamp if field not in row.field_sources else None
    return row.retained_fields.get(field) or native or legacy_native or row.collected_at


def _usable(row: NormalizedPerpSnapshot, field: str) -> bool:
    value = getattr(row, field)
    if row.provider == "deribit" and field == "basis_pct":
        return verified_deribit_basis(row)
    if contract(row) is not None and field != "funding_rate":
        if not verified_perpetual(row):
            return (
                field in {"mark_price", "open_interest_usd"}
                and field in row.retained_fields
                and (price(value) if field == "mark_price" else amount(value)) is not None
            )
        return (price(value) if field == "mark_price" else amount(value)) is not None
    if field == "mark_price":
        if row.provider in {"okx", "bitget"} and not row.field_sources.get(field):
            return False  # Legacy ticker last trades are not verified mark prices.
        return price(value) is not None
    if field == "open_interest_usd":
        return row.normalization_version == FUTURES_OI_VERSION and amount(value) is not None
    if field == "volume_24h_usd":
        return amount(value) is not None
    return value is not None and math.isfinite(value)


def retain_perpetuals(
    current: list[NormalizedPerpSnapshot],
    previous: list[NormalizedPerpSnapshot],
    *,
    as_of: datetime,
    max_age_seconds: int,
) -> list[NormalizedPerpSnapshot]:
    old_groups: dict[tuple, list[NormalizedPerpSnapshot]] = {}
    for row in previous:
        old_groups.setdefault(_identity(row), []).append(row)
    # Conflicting copies of the same observation cannot be resolved by order.
    old = {key: rows[0] for key, rows in old_groups.items() if all(r == rows[0] for r in rows)}
    output = [row.model_copy(deep=True) for row in current]
    identities = {_identity(row) for row in current}
    observed_providers = {row.provider.casefold() for row in current if usable_perpetual(row)}
    for key, row in old.items():
        if key in identities or row.provider.casefold() in observed_providers:
            continue
        if row.expiry and row.expiry < as_of.date().isoformat():
            continue
        output.append(
            NormalizedPerpSnapshot(
                provider=row.provider,
                instrument=row.instrument,
                instrument_type=row.instrument_type,
                expiry=row.expiry,
                collected_at=as_of,
                input_contract_version=row.input_contract_version,
                quote_currency=row.quote_currency,
                oi_currency=row.oi_currency,
            )
        )
    retained = []
    for row in output:
        prior = old.get(_identity(row))
        if prior is None:
            retained.append(row)
            continue
        groups = _groups(row)
        current_clocks = {primary: _clock(row, primary) for primary, _ in groups}
        # A retained quote may move the row's primary display clock backwards.
        # Preserve clocks of other values that arrived in the current packet.
        if row.provider_timestamp:
            for field in (
                "mark_price",
                "index_price",
                "open_interest_usd",
                "funding_rate",
                "volume_24h_usd",
                "open_interest_quote",
                "volume_24h_quote",
                "native_open_interest",
                "open_interest_contracts",
            ):
                if getattr(row, field) is not None and field not in row.field_sources:
                    row.field_timestamps.setdefault(field, row.provider_timestamp)
        for primary, fields in groups:
            if not _usable(prior, primary):
                continue
            clock = _clock(prior, primary)
            if clock.tzinfo is None:
                continue
            clock = clock.astimezone(timezone.utc)
            age = (as_of - clock).total_seconds()
            if age < -30 or age > max_age_seconds:
                continue
            current_clock = current_clocks[primary]
            if _usable(row, primary) and (current_clock.tzinfo is None or current_clock >= clock):
                continue
            for field in fields:
                value = getattr(prior, field)
                setattr(row, field, value)
                if value is None:
                    row.field_timestamps.pop(field, None)
                    row.field_sources.pop(field, None)
                    row.field_clock_basis.pop(field, None)
                    continue
                row.retained_fields[field] = clock
                if field in prior.field_timestamps:
                    row.field_timestamps[field] = prior.field_timestamps[field]
                elif field not in prior.field_sources and prior.provider_timestamp:
                    row.field_timestamps[field] = prior.provider_timestamp
                if field in prior.field_sources:
                    row.field_sources[field] = prior.field_sources[field]
                # A received clock cannot become a provider timestamp on LKG restore.
                if field in prior.field_clock_basis:
                    row.field_clock_basis[field] = prior.field_clock_basis[field]
                else:
                    row.field_clock_basis.pop(field, None)
                if field in row.missing_fields:
                    row.missing_fields.remove(field)
            if primary == "mark_price":
                row.provider_timestamp = prior.provider_timestamp
            if primary == "basis_pct" and row.provider == "deribit":
                row.input_contract_version = prior.input_contract_version
                row.quote_currency, row.oi_currency = prior.quote_currency, prior.oi_currency
        # Don't add an empty expired/unverifiable placeholder from old storage.
        if _identity(row) in identities or row.retained_fields:
            retained.append(row)
    return retained


def expire_retained_fields(
    rows: list[FuturesRow] | list[NormalizedPerpSnapshot],
    *,
    as_of: datetime,
    max_age_seconds: int,
) -> bool:
    """Expire only read copies, even while a published page cache remains valid."""
    changed = False
    for row in rows:
        if native_oi_retained(row) and row.oi_comparison is not None:
            row.oi_comparison = None
            changed = True
        for field, clock in list(row.retained_fields.items()):
            age = (as_of - clock).total_seconds() if clock.tzinfo is not None else None
            if age is not None and -30 <= age <= max_age_seconds:
                continue
            if field in {
                "mark_price",
                "index_price",
                "funding_rate",
                "open_interest_usd",
                "open_interest_contracts",
                "native_open_interest",
                "volume_24h_usd",
                "basis_pct",
                "annualized_basis_pct",
                "oi_change_pct",
                "open_interest_quote",
                "volume_24h_quote",
            } and hasattr(row, field):
                setattr(row, field, None)
            row.retained_fields.pop(field)
            if field == "open_interest_usd" and hasattr(row, "oi_change_pct"):
                row.oi_change_pct = None
            changed = True
    return changed
