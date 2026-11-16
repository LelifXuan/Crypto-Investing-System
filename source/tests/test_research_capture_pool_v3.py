"""The new envelope preserves every field and rejects hostile encoded input."""

import base64
import json
import subprocess
from copy import deepcopy

import pytest
from test_research_divergence_evolution_capture import js

from app.services.research_capture_pool import expand_capture_inputs
from app.services.research_capture_pool_v3 import FIELDS, expand_reading_inputs


def pack(state):
    return js(
        state,
        function="compactReadingInputs",
        module="capture_v3.js",
        argument="data,{minimumBytes:0}",
    )


def source():
    repeated = {
        "price": "123456789012345678901234.1234567890123456789",
        "label": "同源🟢 '~ \\\n证据",
    }
    return {
        **{k: {"items": [repeated] * 30} for k in FIELDS},
        "asset": "BTC",
        "data": {"clock": "2026-10-23"},
    }


def encode(raw):
    return "".join({"~": "~~", "'": "~s", '"': "'", "\\": "~b"}.get(c, c) for c in raw)


def reject(state):
    with pytest.raises(ValueError):
        expand_reading_inputs(state)
    with pytest.raises(subprocess.CalledProcessError):
        js(state, function="expandReadingInputs", module="capture_v3.js")


def test_exact_unicode_and_decimal_roundtrip_and_frozen_decoder_rejection():
    original = source()
    packed = pack(original)
    assert packed["capturePool"]["schema_version"] == "research-capture-envelope-v3"
    assert len(json.dumps(packed, ensure_ascii=False)) < len(
        json.dumps(original, ensure_ascii=False)
    )
    assert expand_reading_inputs(packed) == original
    assert js(packed, function="expandReadingInputs", module="capture_v3.js") == original
    assert pack(packed) == packed
    with pytest.raises(ValueError):
        expand_capture_inputs(packed)


@pytest.mark.parametrize(
    "fault",
    [
        "placeholder",
        "alias",
        "encoding",
        "escape",
        "literal_quote",
        "chunks",
        "chunk_size",
        "missing",
    ],
)
def test_envelope_has_no_hidden_fields_or_noncanonical_escape(fault):
    value = pack(source())
    payload = value["capturePool"]["payload"]
    if fault == "placeholder":
        value["compression"] = {"unexpected": True}
    elif fault == "alias":
        value["capturePool"]["hidden"] = "payload"
    elif fault == "encoding":
        payload["encoding"] = "unknown"
    elif fault == "escape":
        payload["chunks"] = ["~x"]
    elif fault == "literal_quote":
        payload["chunks"] = ['"']
    elif fault == "chunks":
        payload["chunks"] = [""] * 33
    elif fault == "chunk_size":
        payload["chunks"] = ["🟢" * 60001]
    else:
        del value["compression"]
    reject(value)


@pytest.mark.parametrize("encoding", ["json-quote-v1", "lz-bytes-v1"])
@pytest.mark.parametrize(
    "raw", ['{"a":1,"a":2}', "[" * 31 + "0" + "]" * 31, '{ "a":1}', "null", '{"observations":null}']
)
def test_json_is_depth_bounded_canonical_and_structurally_closed(raw, encoding):
    value = pack(source())
    value["capturePool"]["payload"]["encoding"] = encoding
    literal = raw.encode("utf-8")
    framed = b"".join(
        bytes([len(literal[i : i + 128]) - 1]) + literal[i : i + 128]
        for i in range(0, len(literal), 128)
    )
    value["capturePool"]["payload"]["chunks"] = [
        encode(raw) if encoding == "json-quote-v1" else base64.b64encode(framed).decode("ascii")
    ]
    reject(value)


def test_whole_expansion_counts_outer_fields_as_well_as_pooled_evidence():
    value = pack(source())
    value["outside"] = [None] * 40000
    reject(value)
    value = pack(source())
    value["outside"] = "x" * 1000000
    reject(value)


def test_missing_fields_are_not_invented_or_discarded():
    original = source()
    del original["compressionEpisodes"]
    assert pack(original) == original
    assert expand_reading_inputs(deepcopy(original)) == original


@pytest.mark.parametrize(
    "data",
    [
        bytes([128, 0, 0]),
        bytes([128, 0, 1]),
        bytes([128, 0]),
        bytes([2, 97]),
        bytes([0, 255]),
        bytes([0, 97]) + bytes([255, 0, 1]) * 7693,
    ],
    ids=[
        "zero-distance",
        "forward-reference",
        "short-reference",
        "short-literal",
        "invalid-utf8",
        "expansion-limit",
    ],
)
def test_byte_stream_distance_truncation_utf8_and_expansion_are_bounded(data):
    value = pack(source())
    value["capturePool"]["payload"]["chunks"] = [base64.b64encode(data).decode("ascii")]
    reject(value)
