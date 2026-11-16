"""Lossless v24 capture transport; no evidence or interpretation is dropped.

The wire keeps the existing 450KB/20,000-node limits. Repeated JSON containers
are stored once, using backward references only. Expanded inputs still have a
40,000-node/30-depth work budget and a separate 1MB text budget to prevent bombs.
The domain validators and archive reconstruction always see expanded inputs.
"""

FIELDS = frozenset(
    {"observations", "classicModels", "macroReleases", "divergences", "divergenceEvolution"}
)
MARKER = "$reading_ref"
LEGACY_VERSION = "research-capture-json-pool-v1"
VERSION = "research-capture-json-pool-v2"


def capture_inputs(request):
    if request.output.get("version") == "research-reading-v26":
        from app.services.research_capture_pool_v4 import expand_reading_inputs

        return expand_reading_inputs(request.inputs)
    if request.output.get("version") == "research-reading-v25":
        from app.services.research_capture_pool_v3 import expand_reading_inputs

        return expand_reading_inputs(request.inputs)
    if request.output.get("version") != "research-reading-v24":
        return request.inputs
    return expand_capture_inputs(request.inputs)


def expand_capture_inputs(state):
    if "capturePool" not in state:
        return state
    pool = state["capturePool"]
    keys = pool.get("keys") if isinstance(pool, dict) else None
    dictionary = isinstance(pool, dict) and pool.get("schema_version") == VERSION
    if (
        not isinstance(pool, dict)
        or set(pool) != {"schema_version", "fields", "nodes"} | ({"keys"} if dictionary else set())
        or pool["schema_version"] not in {VERSION, LEGACY_VERSION}
        or dictionary
        and (
            not isinstance(keys, list)
            or not 1 <= len(keys) <= 1500
            or any(
                not isinstance(k, str)
                or not 1 <= len(k) <= 120
                or k in {MARKER, "__proto__", "constructor", "prototype"}
                for k in keys
            )
            or len(set(keys)) != len(keys)
        )
        or not isinstance(pool["fields"], dict)
        or not pool["fields"]
        or not set(pool["fields"]) <= FIELDS
        or not isinstance(pool["nodes"], list)
        or not 1 <= len(pool["nodes"]) <= 1500
        or any(state.get(k, ...) is not None for k in pool["fields"])
    ):
        raise ValueError("research_capture_pool_invalid")
    decoded = []
    used = set()

    def read(value, limit):
        if isinstance(value, dict):
            if MARKER in value:
                index = value[MARKER]
                if set(value) != {MARKER} or type(index) is not int or not 0 <= index < limit:
                    raise ValueError("research_capture_pool_reference_invalid")
                used.add(index)
                return decoded[index]
            result = {}
            for key, item in value.items():
                if dictionary:
                    if (
                        not key.isascii()
                        or not key.isdecimal()
                        or str(int(key)) != key
                        or int(key) >= len(keys)
                    ):
                        raise ValueError("research_capture_pool_key_invalid")
                    key = keys[int(key)]
                result[key] = read(item, limit)
            return result
        if isinstance(value, list):
            return [read(v, limit) for v in value]
        if value is None or isinstance(value, (str, bool)) or type(value) is int:
            return value
        raise ValueError("research_capture_pool_value_invalid")

    for index, node in enumerate(pool["nodes"]):
        if isinstance(node, str):
            if not dictionary or not 48 <= len(node) <= 64000:
                raise ValueError("research_capture_pool_node_invalid")
        elif not isinstance(node, (dict, list)) or isinstance(node, dict) and MARKER in node:
            raise ValueError("research_capture_pool_node_invalid")
        decoded.append(read(node, index))
    result = {
        **{k: v for k, v in state.items() if k != "capturePool"},
        **{k: read(v, len(decoded)) for k, v in pool["fields"].items()},
    }
    if used != set(range(len(decoded))):
        raise ValueError("research_capture_pool_unused_nodes")
    # Walking references counts their full expansion each time; an exponential
    # DAG is rejected before any serialization or domain-model construction.
    remaining_nodes, remaining_chars = 40000, 1_000_000

    def budget(value, depth=0):
        nonlocal remaining_nodes, remaining_chars
        remaining_nodes -= 1
        if remaining_nodes < 0 or depth > 30:
            raise ValueError("research_capture_pool_expansion_too_complex")
        if isinstance(value, str):
            remaining_chars -= len(value.encode("utf-8"))
        elif isinstance(value, dict):
            remaining_chars -= sum(len(k.encode("utf-8")) for k in value)
            for child in value.values():
                budget(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                budget(child, depth + 1)
        if remaining_chars < 0:
            raise ValueError("research_capture_pool_expansion_too_large")

    budget(result)
    return result
