"""Immutable grouped HTTP originals, not lossy response projections.

Small-file growth is bounded independently of HTTP page count. Byte strings,
including empty and truncated bodies, survive exact base64/hash round trips.
"""

import base64
import hashlib
import json

MAX_PACK_BYTES = 16 * 1024**2
MAX_RAW_PACK = 8 * 1024**2
MAX_PACKETS = 32
VERSION = "eth-withdrawals-http-pack-v1"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def encode_packets(packets):
    current, size, total, count = [], 0, 0, 0
    for packet, raw in packets:
        if not isinstance(packet, dict) or len(canonical(packet)) > 64 * 1024:
            raise ValueError("http_pack_receipt_size_invalid")
        if not isinstance(raw, bytes) or len(raw) > 4 * 1024**2:
            raise ValueError("http_pack_response_size_invalid")
        total += len(raw)
        count += 1
        if total > 32 * 1024**2 or count > 600:
            raise ValueError("http_pack_capture_budget_exceeded")
        if current and (len(current) == MAX_PACKETS or size + len(raw) > MAX_RAW_PACK):
            yield canonical({"schema_version": VERSION, "packets": current})
            current, size = [], 0
        current.append(
            {
                "receipt": packet,
                "body_sha256": hashlib.sha256(raw).hexdigest(),
                "body_bytes": len(raw),
                "body_base64": base64.b64encode(raw).decode("ascii"),
            }
        )
        size += len(raw)
    if current:
        yield canonical({"schema_version": VERSION, "packets": current})


def decode_packets(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_PACK_BYTES:
        raise ValueError("http_pack_encoded_size_invalid")

    def unique(rows):
        result = {}
        for k, v in rows:
            if k in result:
                raise ValueError("http_pack_duplicate_field")
            result[k] = v
        return result

    def nonexact(value):
        raise ValueError("http_pack_nonexact_number")

    value = json.loads(raw, object_pairs_hook=unique, parse_float=nonexact, parse_constant=nonexact)
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "packets"}
        or value["schema_version"] != VERSION
        or not isinstance(value["packets"], list)
        or not 1 <= len(value["packets"]) <= MAX_PACKETS
    ):
        raise ValueError("http_pack_schema_invalid")
    decoded, total = [], 0
    for entry in value["packets"]:
        if not isinstance(entry, dict) or set(entry) != {
            "receipt",
            "body_sha256",
            "body_bytes",
            "body_base64",
        }:
            raise ValueError("http_pack_entry_schema_invalid")
        if type(entry["body_bytes"]) is not int or not 0 <= entry["body_bytes"] <= 4 * 1024**2:
            raise ValueError("http_pack_original_size_invalid")
        if not isinstance(entry["body_base64"], str) or len(entry["body_base64"]) > 6 * 1024**2:
            raise ValueError("http_pack_base64_size_invalid")
        try:
            body = base64.b64decode(entry["body_base64"], validate=True)
        except (ValueError, TypeError) as e:
            raise ValueError("http_pack_base64_invalid") from e
        if (
            len(body) != entry["body_bytes"]
            or hashlib.sha256(body).hexdigest() != entry["body_sha256"]
            or base64.b64encode(body).decode("ascii") != entry["body_base64"]
        ):
            raise ValueError("http_pack_original_digest_invalid")
        if not isinstance(entry["receipt"], dict):
            raise ValueError("http_pack_receipt_invalid")
        if len(canonical(entry["receipt"])) > 64 * 1024:
            raise ValueError("http_pack_receipt_size_invalid")
        total += len(body)
        if total > MAX_RAW_PACK:
            raise ValueError("http_pack_originals_budget_exceeded")
        decoded.append((entry["receipt"], body))
    return decoded
