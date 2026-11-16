"""Only a complete, coherent received-chain OI ratio may confirm a shadow signal."""

from datetime import date
from decimal import Decimal, DecimalException
from math import isfinite
from typing import Mapping

from app.services.btc_derivatives.option_aggregates import (
    AGGREGATE_VERSION,
    complete_total,
    ratio,
)


def _oi_total(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        value = Decimal(str(value))
    except (ValueError, TypeError, DecimalException):
        return None
    # Aggregates can have more digits than one native quote. Match the summing
    # precision rather than applying the raw per-contract amount limit again.
    return (
        value
        if value.is_finite()
        and value >= 0
        and len(value.as_tuple().digits) <= 1024
        and abs(value.as_tuple().exponent) <= 1024
        else None
    )


def verified_pcr_value(inputs):
    if not isinstance(inputs, Mapping) or inputs.get("contract_version") != AGGREGATE_VERSION:
        return None
    coverage = inputs.get("coverage")
    if not isinstance(coverage, Mapping) or coverage.get("scope") != "received_option_chain":
        return None
    if not isinstance(coverage.get("provider"), str) or not coverage["provider"].strip():
        return None
    try:
        date.fromisoformat(coverage.get("expiry"))
    except (TypeError, ValueError):
        return None
    oi = coverage.get("open_interest")
    if not isinstance(oi, Mapping):
        return None
    for side in ("call", "put"):
        proof = oi.get(side)
        if not isinstance(proof, Mapping) or proof.get("status") != "complete":
            return None
        count = proof.get("option_count")
        if (
            type(count) is not int
            or count <= 0
            or type(proof.get("available_count")) is not int
            or proof["available_count"] != count
            or type(proof.get("conflicting_count")) is not int
            or proof["conflicting_count"] != 0
            or proof.get("reason") is not None
        ):
            return None
    received = coverage.get("received_option_count")
    if type(received) is not int or received < sum(
        oi[side]["option_count"] for side in ("call", "put")
    ):
        return None
    call, put = _oi_total(inputs.get("call_oi")), _oi_total(inputs.get("put_oi"))
    expected = ratio(put, call)
    observed = inputs.get("put_call_oi_ratio")
    if isinstance(observed, bool):
        return None
    try:
        observed = float(observed)
    except (TypeError, ValueError, OverflowError):
        return None
    # Reuse the producer's exact Decimal totals and final float ratio contract.
    # A version label alone cannot turn a contradictory denominator into proof.
    if (
        expected is None
        or not isfinite(observed)
        or observed != expected
        or _oi_total(inputs.get("total_oi")) != complete_total([call, put])
    ):
        return None
    return expected


def pcr_direction(value):
    return "SHORT" if value >= 1.2 else "LONG" if value <= 0.8 else "NEUTRAL"
