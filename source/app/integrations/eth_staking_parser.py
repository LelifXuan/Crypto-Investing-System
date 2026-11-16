"""Public ETH finalized state observations. Provider-reported finality, no market direction."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.schemas.research import EvidenceFact, ResearchHistory

UTC = timezone.utc
GENESIS_TIME = 1606824023
GENESIS_ROOT = "0x4b363db94e286120d76eb905340fdd4e54bfe9f06bf33ff6cf5ad27f511bfe95"
BASE = "https://ethereum-beacon-api.publicnode.com"
FAR_FUTURE_EPOCH = 2**64 - 1


def decode(raw):
    if not isinstance(raw, bytes) or len(raw) > 4 * 1024 * 1024:
        raise ValueError("eth_source_body_invalid_or_oversized")

    def pairs(rows):
        result = {}
        for key, value in rows:
            if key in result:
                raise ValueError("eth_source_duplicate_field")
            result[key] = value
        return result

    def invalid_number(value):
        raise ValueError("eth_source_inexact_or_nonfinite_number")

    return json.loads(
        raw,
        object_pairs_hook=pairs,
        parse_float=invalid_number,
        parse_constant=invalid_number,
    )


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _uint(value, *, hexadecimal=False):
    pattern = r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]{0,15})" if hexadecimal else r"(?:0|[1-9][0-9]{0,19})"
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError("eth_unsigned_integer_invalid")
    number = int(value, 16 if hexadecimal else 10)
    if number > FAR_FUTURE_EPOCH:
        raise ValueError("eth_unsigned_integer_overflow")
    return number


def _hex(value, size=32):
    if (
        not isinstance(value, str)
        or re.fullmatch(r"0x[0-9a-fA-F]{" + str(size * 2) + "}", value) is None
    ):
        raise ValueError("eth_hash_or_address_invalid")
    return value.lower()


def _eth(value):
    whole, fractional = divmod(value, 10**9)
    return f"{whole}.{fractional:09d}"


def _finalized(document):
    if document.get("execution_optimistic") is not False or document.get("finalized") is not True:
        raise ValueError("eth_state_not_reported_finalized")


@dataclass(frozen=True)
class Anchor:
    root: str
    state_root: str
    slot: int
    epoch: int
    event_time: datetime


def anchor(genesis, header, *, received_at):
    received_at = ResearchHistory.aware_utc(received_at)
    if genesis.get("data") != {
        "genesis_time": str(GENESIS_TIME),
        "genesis_validators_root": GENESIS_ROOT,
        "genesis_fork_version": "0x00000000",
    }:
        raise ValueError("eth_mainnet_genesis_mismatch")
    _finalized(header)
    data = header["data"]
    if data.get("canonical") is not True:
        raise ValueError("eth_header_not_canonical")
    message = data["header"]["message"]
    slot = _uint(message["slot"])
    proposer = _uint(message["proposer_index"])
    leaves = [slot.to_bytes(32, "little"), proposer.to_bytes(32, "little")]
    leaves += [
        bytes.fromhex(_hex(message[k])[2:]) for k in ("parent_root", "state_root", "body_root")
    ]
    leaves += [bytes(32)] * 3
    while len(leaves) > 1:
        leaves = [
            hashlib.sha256(leaves[i] + leaves[i + 1]).digest() for i in range(0, len(leaves), 2)
        ]
    root = _hex(data["root"])
    if "0x" + leaves[0].hex() != root:
        raise ValueError("eth_header_merkle_root_mismatch")
    _hex(data["header"]["signature"], 96)
    event = datetime.fromtimestamp(GENESIS_TIME + slot * 12, UTC)
    if event > received_at or received_at - event > timedelta(hours=2):
        raise ValueError("eth_anchor_clock_invalid")
    return Anchor(root, _hex(message["state_root"]), slot, slot // 32, event)


def _fact(metric, event_time, available_at, values, metadata, normalized, source_url):
    encoded = canonical({"metric": metric, "normalized": normalized})
    digest = hashlib.sha256(encoded).hexdigest()
    fact = EvidenceFact(
        family="staking",
        asset="ETH",
        metric=metric,
        source="publicnode",
        source_url=source_url,
        source_event_id=metric + ":" + metadata["observation_identity"],
        revision=digest,
        event_time=event_time,
        available_at=available_at,
        availability_basis="first_observed",
        values=values,
        unit="ETH",
        quality="reported",
        formula_version="eth-staking-stages-v1",
        metadata={
            **metadata,
            "input_document": digest,
            "finality": "provider_reported_not_light_client_verified",
            "market_direction": "not_inferred",
            "exchange_destination": "not_observed",
            "sale": "not_observed",
        },
    )
    return fact, encoded


def state_facts(genesis, header, pending, validators, *, received_at):
    at = ResearchHistory.aware_utc(received_at)
    point = anchor(genesis, header, received_at=at)
    _finalized(pending)
    _finalized(validators)
    expected_version = (
        "fulu" if point.epoch >= 411392 else "electra" if point.epoch >= 364032 else None
    )
    if pending.get("version") != expected_version or expected_version is None:
        raise ValueError("eth_pending_fork_unsupported")
    requests = pending.get("data")
    rows = validators.get("data")
    if (
        not isinstance(requests, list)
        or not isinstance(rows, list)
        or len(requests) > 10000
        or len(rows) > 10000
    ):
        raise ValueError("eth_state_rows_invalid")
    queued = matured = 0
    indexes = set()
    prior_epoch = 0
    for row in requests:
        index = _uint(row["validator_index"])
        amount = _uint(row["amount"])
        epoch = _uint(row["withdrawable_epoch"])
        if amount == 0 or epoch < prior_epoch:
            raise ValueError("eth_pending_request_invalid")
        prior_epoch = epoch
        indexes.add(index)
        queued += amount
        if epoch <= point.epoch:
            matured += amount
    eligible = zero_address = credentials_missing = 0
    eligible_count = zero_count = credentials_missing_count = 0
    seen, public_keys = set(), set()
    for row in rows:
        index = _uint(row["index"])
        balance = _uint(row["balance"])
        validator = row["validator"]
        credential = _hex(validator["withdrawal_credentials"])
        public_key = _hex(validator["pubkey"], 48)
        if not isinstance(validator["slashed"], bool):
            raise ValueError("eth_validator_slashed_invalid")
        exit_epoch = _uint(validator["exit_epoch"])
        withdrawable_epoch = _uint(validator["withdrawable_epoch"])
        _uint(validator["effective_balance"])
        if (
            index in seen
            or public_key in public_keys
            or row.get("status") != "withdrawal_possible"
            or balance == 0
            or not exit_epoch <= withdrawable_epoch <= point.epoch
        ):
            raise ValueError("eth_withdrawable_validator_invalid")
        seen.add(index)
        public_keys.add(public_key)
        if credential.startswith("0x00"):
            credentials_missing += balance
            credentials_missing_count += 1
        elif credential[:4] in {"0x01", "0x02"}:
            if credential[4:26] != "0" * 22:
                raise ValueError("eth_execution_credentials_padding_invalid")
            if credential[-40:] == "0" * 40:
                zero_address += balance
                zero_count += 1
            else:
                eligible += balance
                eligible_count += 1
        else:
            raise ValueError("eth_credentials_prefix_unsupported")
    context = {
        "observation_identity": point.state_root,
        "state_root": point.state_root,
        "beacon_root": point.root,
        "slot": point.slot,
        "epoch": point.epoch,
        "scope": "finalized_state_stock_not_4h_flow",
    }
    common = {"genesis": genesis, "header": header}
    return [
        _fact(
            "pending_partial_withdrawal_requests",
            point.event_time,
            at,
            {"requested": _eth(queued), "epoch_reached_requested": _eth(matured)},
            {
                **context,
                "request_count": len(requests),
                "distinct_validators": len(indexes),
                "amount_basis": "requested_not_guaranteed_payout",
                "execution_eligibility": "not_evaluated",
            },
            {**common, "pending_values_digest": hashlib.sha256(canonical(pending)).hexdigest()},
            BASE + "/eth/v1/beacon/states/" + point.state_root + "/pending_partial_withdrawals",
        ),
        _fact(
            "full_withdrawal_eligible_balances",
            point.event_time,
            at,
            {
                "execution_nonzero_address": _eth(eligible),
                "execution_zero_address": _eth(zero_address),
                "awaiting_execution_credentials": _eth(credentials_missing),
            },
            {
                **context,
                "validator_count": len(rows),
                "eligible_nonzero_address_count": eligible_count,
                "eligible_zero_address_count": zero_count,
                "awaiting_credentials_count": credentials_missing_count,
                "filter": "withdrawal_possible",
                "stage": "protocol_eligible_full_withdrawal_not_paid",
            },
            {
                **common,
                "validator_values_digest": hashlib.sha256(
                    canonical({**validators, "data": sorted(rows, key=lambda r: int(r["index"]))})
                ).hexdigest(),
            },
            BASE + "/eth/v1/beacon/states/" + point.state_root + "/validators",
        ),
    ]
