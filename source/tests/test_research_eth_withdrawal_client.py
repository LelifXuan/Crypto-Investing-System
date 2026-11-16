"""Synthetic transport failures plus independent Ethereum trie oracle vectors."""

import asyncio
import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import httpx
import pytest

from app.integrations.eth_staking_parser import GENESIS_TIME
from app.integrations.eth_staking_public import StakingRate
from app.integrations.eth_withdrawal_commitments import (
    EMPTY_TRIE,
    digest,
    header_fields,
    header_hash,
    integer,
    rlp,
    withdrawal_root,
)
from app.integrations.eth_withdrawal_public import (
    INDEXER,
)
from app.integrations.eth_withdrawal_public import (
    ETHWithdrawalClient as CompactClient,
)
from app.integrations.eth_withdrawal_public import (
    WithdrawalSourceError as CompactError,
)

ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "tests/fixtures/eth_withdrawals"
NOW = datetime(2026, 10, 20, 4, 15, tzinfo=timezone.utc)
START = int(datetime(2026, 10, 20, tzinfo=timezone.utc).timestamp())
VECTORS = json.loads((STAGE / "independent-trie-vectors.json").read_text())


@pytest.mark.parametrize("case", VECTORS, ids=[c["name"] for c in VECTORS])
def test_independent_generic_hexary_trie_oracle(case):
    assert withdrawal_root(case["rows"]) == case["expected_root"]


def test_ethereum_keccak_and_rlp_known_vectors():
    assert digest(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert rlp(0) == b"\x80" and rlp([1, 2]) == bytes.fromhex("c20102")
    assert rlp(b"dog") == bytes.fromhex("83646f67")
    assert EMPTY_TRIE == "0x56e81f171bcc55a6ff8345e692c0f86e5b48e01b996cadc001622fb5e363b421"


@pytest.mark.parametrize("value", [True, -1, 2**64, "01", "0x00", "1.0", 1.0, None])
def test_inexact_or_noncanonical_uint_rejected(value):
    with pytest.raises(ValueError):
        integer(value, json_integer=not isinstance(value, str))


@lru_cache
def fixture(kind, shift=0):
    seed = json.loads((STAGE / "synthetic-seed.json").read_bytes())
    base = seed["execution_header"]
    state = seed["state"]
    number = 10000
    # Last point is 04:00:23, first in-window slot is 00:00:11.
    last_time = START + shift + 14400 + 23
    first = number - 1201
    actual = []
    count = 0 if kind == "empty" else 3 if kind == "some" else 100
    for i in range(count):
        n = first if kind == "some" and i < 2 else number - 2 if kind == "some" else first + i // 16
        actual.append(
            {
                "index": 100 + i,
                "validator_index": i,
                "address": "0x" + (b"\x00" if i == 0 else b"\x11").hex() * 20,
                "amount_gwei": i + 1,
                "block_number": n,
                "timestamp": last_time - (number - n) * 12,
            }
        )
    blocks = {}
    parent = base["parentHash"]
    for n in range(number - 2400, number + 1):
        h = {
            **base,
            "number": hex(n),
            "timestamp": hex(last_time - (number - n) * 12),
            "parentHash": parent,
        }
        withdrawals = [
            {k: v for k, v in row.items() if k not in {"block_number", "timestamp"}}
            for row in actual
            if row["block_number"] == n
        ]
        h["withdrawalsRoot"] = withdrawal_root(withdrawals)
        h["hash"] = "0x" + digest(rlp(header_fields(h))).hex()
        blocks[n] = {
            **h,
            "withdrawals": [
                {
                    "index": hex(r["index"]),
                    "validatorIndex": hex(r["validator_index"]),
                    "amount": hex(r["amount_gwei"]),
                    "address": r["address"],
                }
                for r in withdrawals
            ],
        }
        parent = h["hash"]
    message = state["header"]["data"]["header"]["message"]
    slot = (last_time - GENESIS_TIME) // 12
    message["slot"] = str(slot)
    leaves = [
        slot.to_bytes(32, "little"),
        int(message["proposer_index"]).to_bytes(32, "little"),
    ]
    leaves += [bytes.fromhex(message[k][2:]) for k in ["parent_root", "state_root", "body_root"]]
    leaves += [bytes(32)] * 3
    while len(leaves) > 1:
        leaves = [
            hashlib.sha256(leaves[i] + leaves[i + 1]).digest() for i in range(0, len(leaves), 2)
        ]
    state["header"]["data"]["root"] = "0x" + leaves[0].hex()
    payload = {
        "block_number": str(number),
        "timestamp": str(last_time),
        "block_hash": parent,
        "withdrawals": [],
    }
    state["body"] = {
        "version": "fulu",
        "finalized": True,
        "execution_optimistic": False,
        "data": {
            "message": {**message, "body": {"execution_payload": payload}},
            "signature": state["header"]["data"]["header"]["signature"],
        },
    }
    state.update(blocks=blocks, rows=actual)
    return state


def client(fault=None, kind="some", shift=0, **options):
    data = fixture(kind, shift)
    state = {"calls": 0, "packets": [], "clients": [], "active": 0, "cancelled": 0}
    sibling = asyncio.Event()

    async def serve(request):
        state["calls"] += 1
        if fault == "slow":
            await asyncio.sleep(10)
        path = request.url.path
        if request.method == "POST":
            payload = json.loads(request.content)
            rows = []
            for r in payload:
                if r["method"] == "eth_chainId":
                    value = "0x2" if fault == "chain" else "0x1"
                else:
                    value = copy.deepcopy(data["blocks"][int(r["params"][0], 16)])
                    if r["method"] == "eth_getHeaderByNumber":
                        value.pop("withdrawals")
                        if fault == "head_hash":
                            value["gasUsed"] = "0x1"
                    elif fault == "endpoint_root":
                        value["withdrawals"][0]["amount"] = "0x7"
                rows.append(
                    {
                        "jsonrpc": "2.0",
                        "id": True if fault == "rpc_ids" else r["id"],
                        "result": value,
                    }
                )
            return httpx.Response(200, json=rows)
        if request.url.host == "eth.blockscout.com":
            state["active"] += 1
            try:
                if fault == "sibling_cancel":
                    if int(request.url.params["index"]) == 200:
                        await sibling.wait()
                        return httpx.Response(403, content=b"unavailable")
                    sibling.set()
                    try:
                        await asyncio.sleep(10)
                    except asyncio.CancelledError:
                        state["cancelled"] += 1
                        raise
                if fault == "oversized":
                    return httpx.Response(200, content=b"x" * (1024**2 + 1))
                if fault == "denied":
                    return httpx.Response(403, content=b"unavailable")
                if fault == "retry":
                    return httpx.Response(503, headers={"Retry-After": "0"}, content=b"try later")
                cursor = int(request.url.params["index"])
                selected = [r for r in data["rows"] if r["index"] < cursor]
                selected.append(
                    {
                        "index": 99,
                        "validator_index": 99,
                        "address": "0x" + "22" * 20,
                        "amount_gwei": 1,
                        "block_number": 8798,
                        "timestamp": START + shift - 1,
                    }
                )
                selected = sorted(selected, key=lambda r: r["index"], reverse=True)[:50]
                items = [
                    {
                        "index": r["index"],
                        "validator_index": r["validator_index"],
                        "amount": str(r["amount_gwei"] * 10**9),
                        "block_number": r["block_number"],
                        "timestamp": datetime.fromtimestamp(
                            r["timestamp"], timezone.utc
                        ).isoformat(),
                        "receiver": {"hash": r["address"]},
                    }
                    for r in selected
                ]
                params = {"index": items[-1]["index"], "items_count": 50}
                if fault == "index_gap":
                    items[0]["index"] -= 1
                elif fault == "index_duplicate":
                    items[1]["index"] = items[0]["index"]
                elif fault in {"amount_weifraction", "amount_gwei"}:
                    items[0]["amount"] = str(
                        int(items[0]["amount"]) + (1 if fault.endswith("weifraction") else 10**9)
                    )
                elif fault == "receiver":
                    items[0]["receiver"]["hash"] = "0x" + "33" * 20
                elif fault == "validator":
                    items[0]["validator_index"] += 1
                elif fault == "timestamp":
                    items[0]["timestamp"] = NOW.isoformat()
                elif fault == "block_number":
                    items[0]["block_number"] += 1
                elif fault == "missing_amount":
                    items[0].pop("amount")
                elif fault == "nil_page":
                    items = []
                elif fault == "cursor":
                    params["index"] += 1
                return httpx.Response(200, json={"items": items, "next_page_params": params})
            finally:
                state["active"] -= 1
        key = (
            "genesis"
            if path.endswith("/genesis")
            else "header"
            if path.endswith("/finalized")
            else "body"
        )
        return httpx.Response(200, json=data[key])

    def factory():
        c = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        state["clients"].append(c)
        return c

    def observe(packet, raw):
        state["packets"].append((packet, raw))

    return CompactClient(
        factory=factory,
        observer=observe,
        clock=lambda: NOW + timedelta(seconds=shift),
        rpc_rate=StakingRate(0),
        index_rate=StakingRate(0),
        **options,
    ), state


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["empty", "some", "many"])
async def test_complete_closed_windows_including_true_zero_and_two_partial_blocks(kind):
    c, s = client(kind=kind)
    result = await c.fetch()
    assert result["withdrawals"] == fixture(kind)["rows"]
    assert result["window_start"] == START and result["window_end"] == START + 14400
    assert all(x.is_closed for x in s["clients"]) and s["active"] == 0
    if kind == "empty":
        assert all(p["url"] != INDEXER for p, _ in s["packets"])
    assert c.calls < 100 and c.rpc_items < 1400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    [
        "chain",
        "rpc_ids",
        "head_hash",
        "endpoint_root",
        "index_gap",
        "index_duplicate",
        "amount_weifraction",
        "amount_gwei",
        "receiver",
        "validator",
        "timestamp",
        "block_number",
        "missing_amount",
        "nil_page",
        "cursor",
        "oversized",
        "denied",
        "retry",
    ],
)
async def test_partial_or_tampered_capture_never_returns_success_or_zero(fault):
    c, s = client(fault)
    with pytest.raises((ValueError, KeyError, ExceptionGroup)):
        await c.fetch()
    assert all(x.is_closed for x in s["clients"]) and not s["active"]
    if fault == "oversized":
        assert any(p["truncated"] and len(raw) == 1024**2 for p, raw in s["packets"])
    if fault == "retry":
        assert sum(p["status_code"] == 503 for p, _ in s["packets"]) == 3


@pytest.mark.asyncio
async def test_failure_cancels_indexer_siblings_before_client_closes():
    c, s = client("sibling_cancel", kind="many")
    with pytest.raises(CompactError, match="compact_http_403"):
        await c.fetch()
    assert s["cancelled"] == 1 and s["active"] == 0 and all(x.is_closed for x in s["clients"])


@pytest.mark.asyncio
async def test_deadline_and_external_cancel_close_all_sessions():
    c, s = client("slow", deadline=0.001)
    with pytest.raises(CompactError, match="compact_deadline_exceeded"):
        await c.fetch()
    assert all(x.is_closed for x in s["clients"])
    c, s = client("slow")
    task = asyncio.create_task(c.fetch())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(x.is_closed for x in s["clients"])


@pytest.mark.asyncio
async def test_rpc_write_methods_are_rejected_before_transport():
    c, s = client()
    async with c.factory() as transport:
        with pytest.raises(CompactError, match="not_readonly"):
            await c._rpc(
                transport,
                [
                    {
                        "id": 1,
                        "jsonrpc": "2.0",
                        "method": "eth_sendRawTransaction",
                        "params": [],
                    }
                ],
            )
    assert not s["calls"] and all(x.is_closed for x in s["clients"])


@pytest.mark.parametrize(
    "field",
    [
        "parentHash",
        "stateRoot",
        "transactionsRoot",
        "receiptsRoot",
        "withdrawalsRoot",
        "number",
        "timestamp",
        "gasUsed",
        "gasLimit",
        "baseFeePerGas",
        "blobGasUsed",
        "excessBlobGas",
        "parentBeaconBlockRoot",
        "requestsHash",
    ],
)
def test_execution_header_mutation_changes_commitment(field):
    row = copy.deepcopy(next(iter(fixture("some")["blocks"].values())))
    value = row[field]
    if field in {
        "number",
        "timestamp",
        "gasUsed",
        "gasLimit",
        "baseFeePerGas",
        "blobGasUsed",
        "excessBlobGas",
    }:
        row[field] = hex(int(value, 16) + 1)
    else:
        row[field] = "0x" + ("ff" if value[2:4] != "ff" else "00") + value[4:]
    with pytest.raises(ValueError, match="hash_mismatch"):
        header_hash(row)


def test_future_execution_header_fields_fail_closed():
    row = copy.deepcopy(next(iter(fixture("some")["blocks"].values())))
    row["slotNumber"] = "0x1"
    with pytest.raises(ValueError, match="fork_unsupported"):
        header_hash(row)


@pytest.mark.asyncio
async def test_mid_body_transport_failure_preserves_incomplete_original():
    packets = []
    sessions = []

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"data":'
            raise httpx.ReadError("synthetic interrupted stream")

    def factory():
        c = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Broken()))
        )
        sessions.append(c)
        return c

    c = CompactClient(
        factory=factory,
        observer=lambda p, b: packets.append((p, b)),
        clock=lambda: NOW,
        rpc_rate=StakingRate(0),
    )
    with pytest.raises(CompactError, match="network_incomplete_response"):
        await c.fetch()
    assert len(packets) == 1 and packets[0][0]["truncated"] and packets[0][1] == b'{"data":'
    assert all(c.is_closed for c in sessions)


async def test_chain_check_uses_positive_id_and_rejects_silent_null_response():
    """Live direct/proxy both return HTTP 200/null for a negative batch ID."""
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, content=b"null")

    c = CompactClient(clock=lambda: NOW, rpc_rate=StakingRate(0))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        with pytest.raises(CompactError, match="params_invalid"):
            await c._rpc(
                transport, [{"id": -1, "jsonrpc": "2.0", "method": "eth_chainId", "params": []}]
            )
        assert not calls
        with pytest.raises(CompactError, match="response_invalid"):
            await c._rpc(
                transport, [{"id": 1, "jsonrpc": "2.0", "method": "eth_chainId", "params": []}]
            )
    assert calls[0][0]["id"] == 1
