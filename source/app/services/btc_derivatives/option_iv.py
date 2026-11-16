"""Explicit native IV units; source magnitude never selects a conversion."""

from decimal import Decimal, DecimalException, InvalidOperation
from math import isfinite

from app.services.btc_derivatives.perpetual_contract import get

IV_VERSION = "option-iv-unit.v1"
LEGACY_IV_REASON = "option_iv_unit_unverified"
IV_INPUTS = {
    "deribit": ("option_book.mark_iv", "percent"),
    "okx": ("option_summary.markVol", "fraction"),
    "bybit": ("option_tickers.markIv", "fraction"),
}
IV_HISTORY_FIELDS = (
    "atm_iv",
    "skew_25d",
    "risk_reversal",
    "call_protection_cost_pct",
    "put_protection_cost_pct",
    "debit_spread_cost_pct",
)


def native_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if result.is_finite() else None


def fraction(value, unit):
    native = native_number(value)
    if native is None or native <= 0 or unit not in {"percent", "fraction"}:
        return None
    try:
        converted = float(native / 100 if unit == "percent" else native)
    except (OverflowError, DecimalException):
        return None
    return converted if isfinite(converted) and converted > 0 else None


def iv_record(provider, value):
    field, unit = IV_INPUTS[provider]
    return {
        "iv": fraction(value, unit),
        "native_iv": native_number(value),
        "iv_source_field": field,
        "iv_source_unit": unit,
        "iv_contract_version": IV_VERSION,
    }


def current_iv(row):
    expected = IV_INPUTS.get(get(row, "provider"))
    if not expected or get(row, "iv_contract_version") != IV_VERSION:
        return False
    if (get(row, "iv_source_field"), get(row, "iv_source_unit")) != expected:
        return False
    return get(row, "iv") == fraction(get(row, "native_iv"), expected[1])


def iv_coverage(rows):
    verified = all(current_iv(row) or get(row, "iv") is None for row in rows)
    available = sum(get(row, "iv") is not None and current_iv(row) for row in rows)
    return {
        "version": IV_VERSION if verified else None,
        "status": "verified" if verified and available else "missing" if verified else "unverified",
        "available_count": available,
        "total_option_count": len(rows),
    }


def quarantine_option_iv(envelope):
    affected = [
        row
        for row in envelope.options
        if not current_iv(row) and (row.iv is not None or row.native_iv is not None)
    ]
    for row in affected:
        row.iv = None
        if "iv" not in row.missing_fields:
            row.missing_fields.append("iv")
        if LEGACY_IV_REASON not in row.quality_notes:
            row.quality_notes.append(LEGACY_IV_REASON)
    if affected:
        envelope.snapshot_state = "stale"
        if LEGACY_IV_REASON not in envelope.missing_reasons:
            envelope.missing_reasons.append(LEGACY_IV_REASON)
    return envelope


def verified_iv_history(points):
    """Only derived IV-dependent values are suppressed in read copies."""
    return [
        dict(point)
        if point.get("option_iv_contract_version") == IV_VERSION
        else {
            **point,
            **{key: None for key in IV_HISTORY_FIELDS if key in point},
        }
        for point in points
    ]
