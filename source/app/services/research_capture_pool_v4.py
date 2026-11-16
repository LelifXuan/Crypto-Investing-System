"""A new envelope around the unchanged v24 codec; all evidence is losslessly restored."""

import base64
import binascii
import json

from app.services.research_capture_pool import expand_capture_inputs
from app.services.research_capture_pool_v3 import expand_reading_inputs as expand_prior_inputs

VERSION = "research-capture-envelope-v4"
FIELDS = frozenset(
    {
        "observations",
        "classicModels",
        "macroReleases",
        "divergences",
        "divergenceEvolution",
        "compression",
        "compressionEpisodes",
        "participation",
    }
)


def _lz_unpack(text):
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("research_capture_envelope_base64_invalid") from exc
    if base64.b64encode(data).decode("ascii") != text:
        raise ValueError("research_capture_envelope_base64_noncanonical")
    out, index = bytearray(), 0
    while index < len(data):
        token = data[index]
        index += 1
        length = token + 1 if token < 128 else token - 128 + 3
        if len(out) + length > 1_000_000:
            raise ValueError("research_capture_envelope_byte_expansion_exceeded")
        if token < 128:
            if index + length > len(data):
                raise ValueError("research_capture_envelope_literal_truncated")
            out.extend(data[index : index + length])
            index += length
        else:
            if index + 2 > len(data):
                raise ValueError("research_capture_envelope_reference_truncated")
            distance = data[index] * 256 + data[index + 1]
            index += 2
            if not distance or distance > len(out):
                raise ValueError("research_capture_envelope_distance_invalid")
            for _ in range(length):
                out.append(out[-distance])
    return out.decode("utf-8", errors="strict")


def _unpack(payload):
    if (
        not isinstance(payload, dict)
        or set(payload) != {"encoding", "chunks"}
        or payload["encoding"] not in {"json-quote-v1", "lz-bytes-v1"}
    ):
        raise ValueError("research_capture_envelope_encoding_invalid")
    chunks = payload["chunks"]
    if (
        not isinstance(chunks, list)
        or not 1 <= len(chunks) <= 32
        or any(not isinstance(c, str) or len(c) > 60000 for c in chunks)
    ):
        raise ValueError("research_capture_envelope_chunks_invalid")
    text = "".join(chunks)
    limit = 1_350_000 if payload["encoding"] == "lz-bytes-v1" else 1_000_000
    if len(text.encode("utf-8")) > limit:
        raise ValueError("research_capture_envelope_text_too_large")
    decoded, index = [], 0
    while payload["encoding"] == "json-quote-v1" and index < len(text):
        c = text[index]
        if c == "~":
            index += 1
            if index >= len(text) or text[index] not in {"~", "s", "b"}:
                raise ValueError("research_capture_envelope_escape_invalid")
            decoded.append({"~": "~", "s": "'", "b": "\\"}[text[index]])
        elif c == "'":
            decoded.append('"')
        else:
            if c in {'"', "\\"}:
                raise ValueError("research_capture_envelope_escape_invalid")
            decoded.append(c)
        index += 1
    raw = _lz_unpack(text) if payload["encoding"] == "lz-bytes-v1" else "".join(decoded)
    depth, quoted, escaped = 0, False, False
    for c in raw:
        if quoted:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
        elif c in "{[":
            depth += 1
            if depth > 30:
                raise ValueError("research_capture_envelope_json_too_deep")
        elif c in "}]":
            depth -= 1

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("research_capture_envelope_duplicate_key")
            result[key] = value
        return result

    try:
        value = json.loads(raw, object_pairs_hook=unique)
        if json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) != raw:
            raise ValueError("research_capture_envelope_noncanonical_json")
    except (RecursionError, UnicodeError) as exc:
        raise ValueError("research_capture_envelope_invalid_json") from exc
    return value


def expand_reading_inputs(state):
    pool = state.get("capturePool")
    if not isinstance(pool, dict) or pool.get("schema_version") != VERSION:
        return expand_prior_inputs(state)
    if set(pool) != {"schema_version", "payload"} or any(
        state.get(k, ...) is not None for k in FIELDS
    ):
        raise ValueError("research_capture_envelope_invalid")
    inner = _unpack(pool["payload"])
    p = inner.get("capturePool") if isinstance(inner, dict) else None
    if (
        not isinstance(inner, dict)
        or set(inner) != {"observations", "capturePool"}
        or inner["observations"] is not None
        or not isinstance(p, dict)
        or p.get("schema_version") != "research-capture-json-pool-v2"
        or not isinstance(p.get("fields"), dict)
        or set(p["fields"]) != {"observations"}
    ):
        raise ValueError("research_capture_envelope_payload_invalid")
    # Match the frozen JS decoder's bounded encoded-tree traversal. Text on the
    # wire must not evade that separate limit or the restored 40k-node budget.
    remaining = 20000

    def encoded_budget(value):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise ValueError("research_capture_envelope_encoded_too_complex")
        if isinstance(value, dict) and "$reading_ref" not in value:
            for child in value.values():
                encoded_budget(child)
        elif isinstance(value, list):
            for child in value:
                encoded_budget(child)

    for node in p.get("nodes", []):
        encoded_budget(node)
    encoded_budget(p["fields"]["observations"])
    fields = expand_capture_inputs(inner)["observations"]
    if not isinstance(fields, dict) or set(fields) != FIELDS:
        raise ValueError("research_capture_envelope_fields_invalid")
    result = {**{k: v for k, v in state.items() if k != "capturePool"}, **fields}
    # The inner decoder checks the envelope, while this counts the whole
    # restored input including prices, error flags and all ordinary fields.
    nodes, text_bytes = 40000, 1_000_000

    def walk(value, depth=0):
        nonlocal nodes, text_bytes
        nodes -= 1
        if nodes < 0 or depth > 30:
            raise ValueError("research_capture_envelope_expansion_too_complex")
        if isinstance(value, str):
            text_bytes -= len(value.encode("utf-8"))
        elif isinstance(value, dict):
            if any(
                not isinstance(k, str)
                or len(k) > 120
                or k in {"__proto__", "constructor", "prototype"}
                for k in value
            ):
                raise ValueError("research_capture_envelope_key_invalid")
            text_bytes -= sum(len(k.encode("utf-8")) for k in value)
            for child in value.values():
                walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                walk(child, depth + 1)
        elif (
            value is not None
            and not isinstance(value, bool)
            and not (type(value) is int and abs(value) <= 9007199254740991)
        ):
            raise ValueError("research_capture_envelope_value_invalid")
        if text_bytes < 0:
            raise ValueError("research_capture_envelope_expansion_too_large")

    walk(result)
    return result
