"""Lossless transport equivalence, immutable receipts and bounded hostile DAGs."""

import subprocess
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from test_research_divergence_evolution_capture import js, staged_request, staged_rules
from test_research_publication import publisher as publisher
from test_research_temporal import counts

from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_capture_pool import (
    LEGACY_VERSION,
    MARKER,
    VERSION,
    expand_capture_inputs,
)
from app.services.research_reading_inputs import ReadingError
from app.services.research_readings import ReadingService


def pack(state):
    return js(
        state,
        function="compactCaptureInputs",
        module="evolution_context.js",
        argument="data,{minimumBytes:0}",
    )


async def test_pooled_capture_restores_every_field_and_preserves_archive_references(
    publisher, monkeypatch
):
    monkeypatch.setattr("app.services.research_readings.current_rules", staged_rules)
    request, at = await staged_request(publisher)
    state = pack(request.inputs)
    assert state["capturePool"]["schema_version"] == VERSION
    assert expand_capture_inputs(state) == request.inputs
    assert js(state) == request.output
    assert (
        js(state, function="expandCaptureInputs", module="evolution_context.js") == request.inputs
    )
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    captured = ReadingCaptureRequest(
        request_id=uuid4(), rule_digest=request.rule_digest, inputs=state, output=request.output
    )
    receipt = await service.capture(captured, tenant_id="local", actor_id="qa")
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.request == captured
    assert receipt.divergence_snapshot_ids == tuple(
        sorted(request.inputs["divergenceEvolution"]["dependency_snapshot_ids"])
    )
    assert await service.capture(captured, tenant_id="local", actor_id="qa") == receipt
    # Lossless storage does not exempt the expanded evidence from rebuilding.
    expanded = deepcopy(request.inputs)
    expanded["divergenceEvolution"]["four_hour"]["changes"][0]["validation"] = "999"
    before = await counts(publisher)
    with pytest.raises(ReadingError):
        await service.capture(
            captured.model_copy(update={"request_id": uuid4(), "inputs": pack(expanded)}),
            tenant_id="local",
            actor_id="qa",
        )
    assert await counts(publisher) == before


def wrapper(nodes, fields=None):
    return dict(
        observations=None,
        capturePool=dict(
            schema_version=LEGACY_VERSION,
            nodes=nodes,
            fields=fields if fields is not None else {"observations": {MARKER: len(nodes) - 1}},
        ),
    )


@pytest.mark.parametrize(
    "state",
    [
        wrapper([{MARKER: 0}]),
        wrapper([{"a": {MARKER: 0}}]),
        wrapper([{"a": {MARKER: 1}}, {"x": 1}]),
        wrapper([{"x": 1}], {"observations": {MARKER: -1}}),
        wrapper([{"x": 1}], {"observations": {MARKER: True}}),
        wrapper([{"x": 1}], {"observations": {MARKER: "0"}}),
        wrapper([{"x": 1}], {"observations": {MARKER: 0, "injected": 1}}),
        wrapper([{"x": 1}], {"asset": {MARKER: 0}}),
        wrapper([{"x": 1}], {"observations": {"x": 1}}),
        {**wrapper([{"x": 1}]), "observations": {"existing": "must not be overwritten"}},
    ],
)
def test_invalid_reference_shape_or_placeholder_is_rejected_in_python_and_js(state):
    with pytest.raises(ValueError):
        expand_capture_inputs(state)
    # The JS helper exposes the same reject through its actual reader entry.
    with pytest.raises(subprocess.CalledProcessError):
        js(state, function="expandCaptureInputs", module="evolution_context.js")


def test_exponential_expansion_is_rejected_before_domain_validation():
    nodes = [{"value": "x"}]
    for index in range(16):
        nodes.append({"left": {MARKER: index}, "right": {MARKER: index}})
    with pytest.raises(ValueError, match="too_complex"):
        expand_capture_inputs(wrapper(nodes))
    with pytest.raises(subprocess.CalledProcessError):
        js(wrapper(nodes), function="expandCaptureInputs", module="evolution_context.js")


def test_expansion_depth_and_text_have_independent_budgets():
    nodes = [{"value": "x"}]
    for index in range(31):
        nodes.append({"next": {MARKER: index}})
    with pytest.raises(ValueError, match="too_complex"):
        expand_capture_inputs(wrapper(nodes))
    nodes = [{"value": "x" * 64000}]
    nodes.append([{MARKER: 0} for _ in range(20)])
    with pytest.raises(ValueError, match="too_large"):
        expand_capture_inputs(wrapper(nodes))


@pytest.mark.parametrize("fault", ["alias", "index", "duplicate", "prototype", "version"])
def test_key_dictionary_is_bijective_and_cannot_alias_hidden_fields(fault):
    value = wrapper([{"0": "valid"}])
    pool = value["capturePool"]
    pool.update(schema_version=VERSION, keys=["description"])
    assert expand_capture_inputs(value)["observations"] == {"description": "valid"}
    if fault == "alias":
        pool["nodes"][0] = {"00": "invalid"}
    elif fault == "index":
        pool["nodes"][0] = {"1": "invalid"}
    elif fault == "duplicate":
        pool["keys"] *= 2
    elif fault == "prototype":
        pool["keys"] = ["__proto__"]
    else:
        pool["schema_version"] = "unknown"
    with pytest.raises(ValueError):
        expand_capture_inputs(value)
    with pytest.raises(subprocess.CalledProcessError):
        js(value, function="expandCaptureInputs", module="evolution_context.js")


def test_long_decimal_strings_unicode_and_container_pool_are_lossless():
    price = "12345678901234567890123456789012.12345678901234567890123456789012"
    source = dict(
        observations={"label": "同一证据🟢", "levels": [dict(lower=price, upper=price)] * 20}
    )
    pooled = pack(source)
    assert any(isinstance(n, str) for n in pooled["capturePool"]["nodes"])
    assert expand_capture_inputs(pooled) == source
    assert js(pooled, function="expandCaptureInputs", module="evolution_context.js") == source


@pytest.mark.parametrize(
    "size,key", [(30, False), (48, False), (64000, False), (80, True), (120, True)]
)
def test_supplementary_unicode_uses_the_same_code_point_limits_as_python(size, key):
    value = "🟢" * size
    source = (
        dict(observations={value: [{"lower": "1" * 64, "upper": "1" * 64}] * 20})
        if key
        else dict(observations={"labels": [value] * 2})
    )
    pooled = pack(source)
    assert expand_capture_inputs(pooled) == source
    assert js(pooled, function="expandCaptureInputs", module="evolution_context.js") == source


@pytest.mark.parametrize("key", [False, True])
def test_oversized_unicode_is_rejected_by_both_expanders(key):
    value = "🟢" * (121 if key else 64001)
    source = (
        dict(observations={value: [{"lower": "1" * 64, "upper": "1" * 64}] * 20})
        if key
        else dict(observations={"labels": [value] * 2})
    )
    pooled = pack(source)
    with pytest.raises(ValueError):
        expand_capture_inputs(pooled)
    with pytest.raises(subprocess.CalledProcessError):
        js(pooled, function="expandCaptureInputs", module="evolution_context.js")
