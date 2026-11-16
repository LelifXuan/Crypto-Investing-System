"""Bounded EIP-4895 withdrawal tries and post-Prague execution header commitments.

Hash integrity does not independently establish PoS finality.
"""

import re
from datetime import datetime, timezone

from Crypto.Hash import keccak


def digest(raw):
    return keccak.new(digest_bits=256, data=raw).digest()


def rlp(value):
    if type(value) is int:
        if value < 0:
            raise ValueError("negative_rlp_integer")
        value = value.to_bytes((value.bit_length() + 7) // 8, "big")
    if isinstance(value, bytes):
        if len(value) == 1 and value[0] < 128:
            return value
        payload, short, long = value, 128, 183
    elif isinstance(value, list):
        payload, short, long = b"".join(rlp(v) for v in value), 192, 247
    else:
        raise ValueError("invalid_rlp_type")
    if len(payload) < 56:
        return bytes([short + len(payload)]) + payload
    length = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
    return bytes([long + len(length)]) + length + payload


def integer(value, bits=64, *, hexadecimal=False, json_integer=False):
    if json_integer:
        if type(value) is not int or not 0 <= value < 2**bits:
            raise ValueError("withdrawal_integer_invalid")
        return value
    pattern = r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)" if hexadecimal else r"(?:0|[1-9][0-9]*)"
    if not isinstance(value, str) or len(value) > 80 or re.fullmatch(pattern, value) is None:
        raise ValueError("withdrawal_integer_encoding_invalid")
    result = int(value, 16 if hexadecimal else 10)
    if result >= 2**bits:
        raise ValueError("withdrawal_integer_overflow")
    return result


def binary(value, size):
    if (
        not isinstance(value, str)
        or re.fullmatch(r"0x[0-9a-fA-F]{" + str(size * 2) + "}", value) is None
    ):
        raise ValueError("withdrawal_hex_invalid")
    return bytes.fromhex(value[2:])


EMPTY_TRIE = "0x" + digest(rlp(b"")).hex()
EMPTY_OMMERS = "0x" + digest(rlp([])).hex()


def withdrawal_root(rows):
    """Fixed <=16 list keys: RLP(0)=0x80; RLP(1..15)=single bytes.

    Use the position in this block, not the global withdrawal index, as trie key.
    Child nodes shorter than 32 bytes must be embedded as RLP lists, not hashes.
    """
    if not isinstance(rows, list) or len(rows) > 16:
        raise ValueError("withdrawal_block_count_invalid")
    values = []
    for row in rows:
        if set(row) != {"index", "validator_index", "address", "amount_gwei"}:
            raise ValueError("withdrawal_row_fields_invalid")
        values.append(
            rlp(
                [
                    integer(row["index"], json_integer=True),
                    integer(row["validator_index"], json_integer=True),
                    binary(row["address"], 20),
                    integer(row["amount_gwei"], json_integer=True),
                ]
            )
        )
    if not values:
        return EMPTY_TRIE
    if len(values) == 1:
        return "0x" + digest(rlp([b"\x20\x80", values[0]])).hex()

    def ref(node):
        encoded = rlp(node)
        return node if len(encoded) < 32 else digest(encoded)

    low = [b""] * 17
    for index, value in enumerate(values[1:], 1):
        low[index] = ref([b"\x20", value])
    root = [b""] * 17
    root[0] = ref([b"\x31", values[1]]) if len(values) == 2 else ref(low)
    root[8] = ref([b"\x30", values[0]])
    return "0x" + digest(rlp(root)).hex()


def header_fields(header):
    """Current Fulu/Prague fields only; future hash fields fail closed."""
    if any(k in header for k in ("blockAccessListHash", "slotNumber")):
        raise ValueError("execution_header_fork_unsupported")
    if (
        header["sha3Uncles"].lower() != EMPTY_OMMERS
        or integer(header["difficulty"], 256, hexadecimal=True) != 0
    ):
        raise ValueError("execution_header_not_postmerge")
    extra = header["extraData"]
    if not isinstance(extra, str) or re.fullmatch(r"0x(?:[0-9a-fA-F]{2}){0,32}", extra) is None:
        raise ValueError("execution_header_extra_data_invalid")
    value = [
        binary(header["parentHash"], 32),
        binary(header["sha3Uncles"], 32),
        binary(header["miner"], 20),
        binary(header["stateRoot"], 32),
        binary(header["transactionsRoot"], 32),
        binary(header["receiptsRoot"], 32),
        binary(header["logsBloom"], 256),
        0,
        *[
            integer(header[k], hexadecimal=True)
            for k in ("number", "gasLimit", "gasUsed", "timestamp")
        ],
        bytes.fromhex(extra[2:]),
        binary(header["mixHash"], 32),
        binary(header["nonce"], 8),
        integer(header["baseFeePerGas"], 256, hexadecimal=True),
        binary(header["withdrawalsRoot"], 32),
        integer(header["blobGasUsed"], hexadecimal=True),
        integer(header["excessBlobGas"], hexadecimal=True),
        binary(header["parentBeaconBlockRoot"], 32),
        binary(header["requestsHash"], 32),
    ]
    if value[14] != bytes(8):
        raise ValueError("execution_header_nonce_invalid")
    return value


def header_hash(header):
    actual = "0x" + digest(rlp(header_fields(header))).hex()
    if actual != "0x" + binary(header["hash"], 32).hex():
        raise ValueError("execution_header_hash_mismatch")
    return actual


def native_rows(block):
    return [
        {
            "index": integer(w["index"], hexadecimal=True),
            "validator_index": integer(w["validatorIndex"], hexadecimal=True),
            "address": "0x" + binary(w["address"], 20).hex(),
            "amount_gwei": integer(w["amount"], hexadecimal=True),
        }
        for w in block["withdrawals"]
    ]


def indexed_row(row):
    """Blockscout publishes Wei; execution withdrawals encode Gwei."""
    wei = integer(row["amount"], 96)
    if wei % 10**9:
        raise ValueError("withdrawal_wei_not_integral_gwei")
    gwei = wei // 10**9
    integer(gwei, json_integer=True)
    stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset().total_seconds() != 0 or stamp.microsecond:
        raise ValueError("withdrawal_indexer_clock_invalid")
    return {
        "index": integer(row["index"], json_integer=True),
        "validator_index": integer(row["validator_index"], json_integer=True),
        "address": "0x" + binary(row["receiver"]["hash"], 20).hex(),
        "amount_gwei": gwei,
        "block_number": integer(row["block_number"], json_integer=True),
        "timestamp": int(stamp.astimezone(timezone.utc).timestamp()),
    }
