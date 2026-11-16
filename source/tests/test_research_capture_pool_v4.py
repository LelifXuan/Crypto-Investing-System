"""Participation evidence survives the new envelope under the existing work budgets."""

import base64
import json
import subprocess
from copy import deepcopy

import pytest
from test_research_capture_pool_v3 import encode, source
from test_research_divergence_evolution_capture import js

from app.services.research_capture_pool_v3 import expand_reading_inputs as expand_prior_inputs
from app.services.research_capture_pool_v4 import FIELDS, expand_reading_inputs


def original():
    return {**source(), "participation": {"pairs": [source()] * 3}, "participationError": False}


def pack(state):
    return js(
        state,
        function="compactReadingInputs",
        module="capture_v4.js",
        argument="data,{minimumBytes:0}",
    )


def reject(state):
    with pytest.raises(ValueError):
        expand_reading_inputs(state)
    with pytest.raises(subprocess.CalledProcessError):
        js(state, function="expandReadingInputs", module="capture_v4.js")


def test_unicode_exact_decimal_and_all_evidence_roundtrip():
    state = original()
    packed = pack(state)
    assert packed["capturePool"]["schema_version"] == "research-capture-envelope-v4"
    assert expand_reading_inputs(packed) == state
    assert js(packed, function="expandReadingInputs", module="capture_v4.js") == state
    assert pack(packed) == packed
    with pytest.raises(ValueError):
        expand_prior_inputs(packed)
    with pytest.raises(subprocess.CalledProcessError):
        js(packed, function="expandReadingInputs", module="capture_v3.js")
    prior = js(
        source(),
        function="compactReadingInputs",
        module="capture_v3.js",
        argument="data,{minimumBytes:0}",
    )
    assert expand_reading_inputs(prior) == source()
    assert js(prior, function="expandReadingInputs", module="capture_v4.js") == source()


@pytest.mark.parametrize("field", sorted(FIELDS))
def test_outer_evidence_cannot_shadow_encoded_evidence(field):
    value = pack(original())
    value[field] = {"changed": True}
    reject(value)


@pytest.mark.parametrize(
    "raw",
    ['{"a":1,"a":2}', "[" * 31 + "0" + "]" * 31, '{ "a":1}', "null", '{"observations":null}'],
)
@pytest.mark.parametrize("encoding", ["json-quote-v1", "lz-bytes-v1"])
def test_encoded_json_cannot_evade_shape_depth_or_canonical_checks(raw, encoding):
    value = pack(original())
    payload = value["capturePool"]["payload"]
    payload["encoding"] = encoding
    literal = raw.encode("utf-8")
    framed = b"".join(
        bytes([len(literal[i : i + 128]) - 1]) + literal[i : i + 128]
        for i in range(0, len(literal), 128)
    )
    payload["chunks"] = [
        encode(raw) if encoding == "json-quote-v1" else base64.b64encode(framed).decode("ascii")
    ]
    reject(value)


@pytest.mark.parametrize("fault", ["nodes", "bytes", "stream", "alias", "chunks"])
def test_expansion_limits_and_malformed_envelopes_are_rejected(fault):
    value = pack(original())
    if fault == "nodes":
        value["outside"] = [None] * 40000
    elif fault == "bytes":
        value["outside"] = "x" * 1000000
    elif fault == "stream":
        value["capturePool"]["payload"] = {
            "encoding": "lz-bytes-v1",
            "chunks": [base64.b64encode(bytes([128, 0, 0])).decode("ascii")],
        }
    elif fault == "alias":
        value["capturePool"]["hidden"] = "payload"
    else:
        value["capturePool"]["payload"]["chunks"] = [""] * 33
    reject(value)


def test_incomplete_evidence_is_not_silently_filled_or_dropped():
    state = original()
    del state["participation"]
    assert pack(state) == state
    assert expand_reading_inputs(deepcopy(state)) == state
    assert len(json.dumps(pack(original())).encode()) < 450000
