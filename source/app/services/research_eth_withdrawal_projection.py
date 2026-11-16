"""Exact projection from the independently replayed complete-window capture."""

import hashlib
from datetime import datetime, timezone

from app.integrations.eth_staking_parser import _eth, anchor, canonical
from app.schemas.research import EvidenceFact, ResearchHistory


def withdrawal_fact(result, observed_at):
    observed_at = ResearchHistory.aware_utc(observed_at)
    point = anchor(result["genesis"], result["beacon_header"], received_at=observed_at)
    start, end = result["window_start"], result["window_end"]
    if (
        type(start) is not int
        or type(end) is not int
        or start < 0
        or end - start != 14400
        or end % 14400
        or end > int(observed_at.timestamp())
    ):
        raise ValueError("eth_withdrawal_projection_window_invalid")
    rows = result["withdrawals"]
    total = sum(r["amount_gwei"] for r in rows)
    zero = sum(r["amount_gwei"] for r in rows if r["address"] == "0x" + "00" * 20)
    headers = sorted(result["headers"].items(), key=lambda item: int(item[0]))
    normalized = canonical(
        {
            "genesis": result["genesis"],
            "beacon_header": result["beacon_header"],
            "anchor_hash": result["anchor_hash"],
            "window_start": start,
            "window_end": end,
            "first_block": result["first_block"],
            "after_block": result["after_block"],
            "headers_digest": hashlib.sha256(canonical([h for _, h in headers])).hexdigest(),
            "withdrawals_digest": hashlib.sha256(canonical(rows)).hexdigest(),
        }
    )
    digest = hashlib.sha256(normalized).hexdigest()
    start_at, end_at = (
        datetime.fromtimestamp(start, timezone.utc),
        datetime.fromtimestamp(end, timezone.utc),
    )
    fact = EvidenceFact(
        family="staking",
        asset="ETH",
        metric="actual_withdrawals_4h",
        source="publicnode_blockscout",
        source_url="https://eth.blockscout.com/api/v2/withdrawals",
        source_event_id=f"eth-withdrawals:{start}:{end}",
        revision=digest,
        event_time=end_at,
        available_at=observed_at,
        availability_basis="first_observed",
        values={
            "total": _eth(total),
            "zero_address": _eth(zero),
            "nonzero_address": _eth(total - zero),
        },
        unit="ETH",
        quality="reported",
        formula_version="eth-withdrawal-commitments-v1",
        metadata={
            "input_document": digest,
            "scope": "complete_closed_4h_withdrawals",
            "window_start": start_at.isoformat(),
            "window_end": end_at.isoformat(),
            "beacon_root": point.root,
            "execution_anchor_hash": result["anchor_hash"],
            "block_count": result["after_block"] - result["first_block"],
            "withdrawal_count": len(rows),
            "first_index": rows[0]["index"] if rows else None,
            "last_index": rows[-1]["index"] if rows else None,
            "amount_basis": "rewards_and_principal_not_separated",
            "finality": "provider_reported_not_light_client_verified",
            "integrity": "execution_header_keccak_and_withdrawal_trie_verified",
            "market_direction": "not_inferred",
            "exchange_destination": "not_observed",
            "sale": "not_observed",
        },
    )
    return fact, normalized
