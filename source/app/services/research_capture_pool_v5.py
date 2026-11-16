"""Lossless v27 FOMC envelope with the unchanged v4 byte decoder and budgets."""

from app.services.research_capture_pool import expand_capture_inputs
from app.services.research_capture_pool_v4 import _unpack
from app.services.research_capture_pool_v4 import (
    expand_reading_inputs as expand_prior_inputs,
)

VERSION = "research-capture-envelope-v5"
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
        "fomcContext",
    }
)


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
    policy = fields["fomcContext"]
    if isinstance(policy, dict) and policy.get("schema_version") == "research-fomc-json-v1":
        if (
            set(policy) != {"schema_version", "payload"}
            or not isinstance(policy["payload"], dict)
            or policy["payload"].get("encoding") != "json-quote-v1"
        ):
            raise ValueError("research_capture_fomc_framing_invalid")
        fields["fomcContext"] = _unpack(policy["payload"])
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
