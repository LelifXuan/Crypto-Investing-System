"""Named published inputs for downstream research; no prose or vote inference."""

from math import isfinite
from typing import Mapping

CONTEXT_INPUT_VERSION = "btc-derivatives-context-inputs.v1"
STATE_FIELDS = (
    "price_oi_state",
    "funding_state",
    "iv_state",
    "skew_state",
    "basis_state",
    "hedge_cost_state",
    "data_quality_status",
)


def context_input_packet(**states):
    return {
        "contract_version": CONTEXT_INPUT_VERSION,
        **{field: states.get(field) for field in STATE_FIELDS},
    }


def read_context_inputs(analysis):
    packet = analysis.get("context_inputs") if isinstance(analysis, Mapping) else None
    if not isinstance(packet, Mapping) or packet.get("contract_version") != CONTEXT_INPUT_VERSION:
        return {}
    return context_input_packet(
        **{
            field: packet.get(field) if isinstance(packet.get(field), str) else None
            for field in STATE_FIELDS
        }
    )


def basis_input_state(values):
    values = list(values)
    try:
        invalid = not values or any(
            isinstance(value, bool) or not isfinite(value) for value in values
        )
    except (TypeError, ValueError, OverflowError):
        invalid = True
    if invalid:
        return "data_insufficient"
    # Existing observed annualized-basis band; absence is not a neutral reading.
    return "basis_rising" if sum(values) / len(values) > 0.08 else "neutral"
