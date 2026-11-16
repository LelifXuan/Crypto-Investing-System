"""Exact byte retention and bounded, tamper-evident grouped originals."""

import json

import pytest

from app.integrations.eth_withdrawal_packs import canonical, decode_packets, encode_packets


@pytest.mark.parametrize("count", [1, 31, 32, 33, 64, 600])
def test_exact_originals_and_receipts_across_pack_boundaries(count):
    originals = [
        (
            {"method": "GET", "status_code": 200, "position": i},
            bytes(range(256)) + str(i).encode(),
        )
        for i in range(count)
    ]
    encoded = list(encode_packets(iter(originals)))
    assert len(encoded) == (count + 31) // 32
    assert [p for raw in encoded for p in decode_packets(raw)] == originals


def test_empty_and_incomplete_http_bodies_remain_distinct_from_complete_proof():
    originals = [
        ({"status_code": 200, "truncated": True}, b'{"data":'),
        ({"status_code": 503, "truncated": False}, b""),
        ({"status_code": 200, "truncated": False}, b'{"items":[]}'),
    ]
    assert decode_packets(next(encode_packets(originals))) == originals


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "bytes",
        "bool_size",
        "base64",
        "padding_bits",
        "entry_fields",
        "schema",
        "empty",
        "metadata",
    ],
)
def test_tampered_pack_rejects_before_originals_are_trusted(fault):
    value = json.loads(next(encode_packets([({"status_code": 200}, b"f")])))
    entry = value["packets"][0]
    if fault == "digest":
        entry["body_sha256"] = "0" * 64
    elif fault == "bytes":
        entry["body_bytes"] = 5
    elif fault == "bool_size":
        entry["body_bytes"] = True
    elif fault == "base64":
        entry["body_base64"] = "!"
    elif fault == "padding_bits":
        entry["body_base64"] = "Zh=="
    elif fault == "entry_fields":
        entry["unexpected"] = "value"
    elif fault == "schema":
        value["schema_version"] = "unknown"
    elif fault == "empty":
        value["packets"] = []
    else:
        entry["receipt"] = {"note": "x" * (64 * 1024)}
    with pytest.raises(ValueError):
        decode_packets(canonical(value))


@pytest.mark.parametrize("fault", ["one_body", "capture_bytes", "capture_packets", "metadata"])
def test_encoder_bounds_are_not_just_decoder_checks(fault):
    if fault == "one_body":
        value = [({}, bytes(4 * 1024**2 + 1))]
    elif fault == "capture_bytes":
        value = [({}, bytes(4 * 1024**2))] * 9
    elif fault == "capture_packets":
        value = [({}, b"")] * 601
    else:
        value = [({"note": "x" * (64 * 1024)}, b"x")]
    with pytest.raises(ValueError):
        list(encode_packets(value))


def test_original_byte_limit_splits_before_base64_pushes_document_above_limit():
    originals = [({"position": i}, bytes(4 * 1024**2)) for i in range(3)]
    encoded = list(encode_packets(originals))
    assert len(encoded) == 2 and all(len(x) < 16 * 1024**2 for x in encoded)
    assert [p for raw in encoded for p in decode_packets(raw)] == originals


def test_duplicate_keys_and_oversized_pack_reject():
    with pytest.raises(ValueError):
        decode_packets(b'{"schema_version":"a","schema_version":"b"}')
    with pytest.raises(ValueError):
        decode_packets(bytes(16 * 1024**2 + 1))
