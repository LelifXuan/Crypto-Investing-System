"""Withdraw contaminated shadow aggregates from read copies, never trade facts."""

from copy import deepcopy
from decimal import Decimal
from typing import Mapping

from .pcr_provenance import pcr_direction, verified_pcr_value

PROJECTION_VERSION = "shadow-pcr-proof.v1"


def _verified_signal(signal, coverage):
    metadata = signal.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    if "option_aggregate" in metadata:
        proofs = [metadata["option_aggregate"]]
    else:
        # Older valid publications already preserved the complete input record.
        # They need not be discarded just because signal-local metadata is older.
        proofs = [
            row.get("value")
            for row in coverage
            if row.get("indicator_key") == "put_call_ratios"
            and row.get("source_page") == "btc_derivatives"
            and row.get("window") == signal.get("window")
        ]
    values = [verified_pcr_value(proof) for proof in proofs]
    if not values or any(value is None for value in values):
        return False
    identities = {
        (
            proof["coverage"]["provider"],
            proof["coverage"]["expiry"],
            Decimal(str(proof["call_oi"])),
            Decimal(str(proof["put_oi"])),
        )
        for proof in proofs
    }
    return len(identities) == 1 and signal.get("direction") == pcr_direction(values[0])


def project_cached_pcr_shadow(payload):
    source_rows = payload.get("signal_coverage")
    source_rows = source_rows if isinstance(source_rows, list) else []
    coverage = [row for row in source_rows if isinstance(row, Mapping)]
    invalid = {
        index
        for index, row in enumerate(source_rows)
        if isinstance(row, Mapping)
        and row.get("indicator_key") == "put_call_oi_ratio"
        and row.get("usage_status") in {"used", "downgrade", "block"}
        and not _verified_signal(row, coverage)
    }
    if not invalid:
        return payload
    invalid_windows = {source_rows[index].get("window") for index in invalid}
    view = deepcopy(payload)
    for index, row in enumerate(view["signal_coverage"]):
        if index in invalid:
            row.update(usage_status="excluded", usage_reason="option_aggregate_contract_unverified")
            metadata = row.get("metadata")
            row["metadata"] = {
                **(metadata if isinstance(metadata, Mapping) else {}),
                "usage_status": "excluded",
                "usage_reason": "option_aggregate_contract_unverified",
            }
        elif (
            isinstance(row, Mapping)
            and row.get("indicator_key") == "put_call_ratios"
            and row.get("source_page") == "btc_derivatives"
            and row.get("window") in invalid_windows
        ):
            row.update(
                usage_status="diagnostic", usage_reason="option_aggregate_contract_unverified"
            )
    # The old aggregate cannot be corrected by subtracting a vote on a GET.
    # Other independent module cards remain; active decisions/levels/UTC/identity
    # stay byte-for-byte equivalent to the published source values.
    view["direction_resolution"] = {
        "evaluation_mode": "shadow",
        "affects_active_decision": False,
        "status": "input_unverified",
    }
    cross_validation = view.get("cross_validation")
    cross_validation = cross_validation if isinstance(cross_validation, dict) else {}
    view["cross_validation"] = {
        **cross_validation,
        "status": "input_unverified",
        "matrix": [
            row for row in cross_validation.get("matrix", []) if row.get("module") != "derivatives"
        ],
        "conflicts": [],
    }
    shadow = view.get("shadow_evaluation")
    shadow = shadow if isinstance(shadow, dict) else {}
    view["shadow_evaluation"] = shadow
    for key in ("candidate_conclusion", "cross_validation", "validation"):
        shadow.pop(key, None)
    shadow.update(
        status="input_unverified",
        affects_active_decision=False,
        input_projection_contract=PROJECTION_VERSION,
    )
    operation = view.get("market_operation") or {}
    if "operation_cards" in operation:
        operation["operation_cards"] = [
            card for card in operation["operation_cards"] if card.get("key") != "derivatives"
        ]
    if "operation_cards" in view:
        view["operation_cards"] = [
            card for card in view["operation_cards"] if card.get("key") != "derivatives"
        ]
    governance = view.get("horizon_governance") or {}
    for key in ("governance_cards", "shadow_allowed_actions", "shadow_blocked_actions"):
        if key in governance:
            governance[key] = []
    return view
