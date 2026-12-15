"""Full v27 publication, legacy receipt bounds and bounded transport framing."""

import json
import subprocess
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_research_divergence_evolution_capture import js, version_rules
from test_research_fomc import KNOWN, store_registered
from test_research_fomc import registered as registered
from test_research_publication import publisher as publisher
from test_research_readings import capture_request
from test_research_temporal import counts

from app.schemas.research_reading import ReadingCaptureRequest, ReadingReceipt
from app.services import research_readings
from app.services.research_archive_inventory import inventory_archive
from app.services.research_capture_pool_v5 import FIELDS, expand_reading_inputs
from app.services.research_fomc_context import FomcMarketContextService
from app.services.research_reading_inputs import ReadingError
from app.services.research_reading_rules import validate_artifact
from app.services.research_readings import ReadingService


async def candidate(pub, registered, *, formula="crypto-price-v3"):
    original = await capture_request(pub, observed=False, formula=formula)
    await store_registered(pub, registered)
    state = deepcopy(original.inputs)
    state["data"]["generated_at"] = KNOWN.isoformat()
    for view in state["data"]["prices"]:
        view["status"] = "stale"
    for key in ("classicModels", "macroReleases", "divergences", "divergenceEvolution"):
        state[key] = None
    for key in ("macroReleasesError", "divergenceEvolutionError"):
        state[key] = False
    state["classicModelsErrors"] = dict(fourHour=False, daily=False)
    state["divergences"] = dict(current=None)
    state["divergenceErrors"] = dict(current=False)
    roots = {
        view["series"]["timeframe"]: view["snapshot"]["snapshot_id"]
        for view in state["data"]["prices"]
    }
    state["fomcContext"] = (
        await FomcMarketContextService(pub, clock=lambda: KNOWN).read(
            asset="BTC",
            product="SPOT",
            as_of=KNOWN,
            four_hour_snapshot_id=roots["4h"],
            day_snapshot_id=roots["1d"],
        )
    ).model_dump(mode="json")
    state["fomcContextError"] = False
    return state


@pytest.mark.parametrize("version,formula", [(27, "crypto-price-v2"), (28, "crypto-price-v3")])
@pytest.mark.parametrize("pooled", [False, True])
async def test_full_capture_retry_readback_and_protected_policy_sources(
    publisher, registered, monkeypatch, pooled, version, formula
):
    state = await candidate(publisher, registered, formula=formula)
    rules = version_rules(f"research-reading-v{version}")
    # Tiny one-decision fixtures need not compress profitably. Exercise the
    # documented literal framing directly rather than fabricate more facts.
    inputs = framed_state(state["fomcContext"], source=state) if pooled else state
    if pooled:
        assert inputs["capturePool"]["schema_version"] == "research-capture-envelope-v5"
        assert expand_reading_inputs(inputs) == state
    expected = js(state, module=f"reading_v{version}.js")
    assert js(inputs, module=f"reading_v{version}.js") == expected
    request = ReadingCaptureRequest(
        request_id=uuid4(),
        rule_digest=rules.rule_digest,
        inputs=inputs,
        output=expected,
    )
    monkeypatch.setattr(research_readings, "current_rules", lambda: rules)
    service = ReadingService(publisher, clock=lambda: KNOWN + timedelta(minutes=1))
    before = await counts(publisher)
    receipt = await service.capture(request, tenant_id="local", actor_id="qa")
    assert await counts(publisher) == (before[0] + 1, before[1])
    assert await service.capture(request, tenant_id="local", actor_id="retry") == receipt
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.request == request and len(detail.artifact.rules.files) == 33
    validate_artifact(detail.artifact.model_dump(mode="json"), receipt)
    assert state["fomcContext"]["current"]["events"][0]["decision"]["fact_id"] in receipt.fact_ids
    assert len(receipt.macro_price_snapshot_ids) == 2
    assert (await service.page(tenant_id="local", asset="BTC", product="SPOT")).items == (receipt,)
    audit = inventory_archive(
        publisher.documents.root.parent / "publication.db",
        publisher.documents.root,
        now=KNOWN + timedelta(minutes=2),
    )
    assert not audit.issues


async def test_omitted_optional_family_is_unavailable_without_mutating_wire_inputs(publisher):
    current = await capture_request(publisher, observed=False)
    assert "fomcContext" not in current.inputs and "fomcContextError" not in current.inputs
    assert current.output["version"] == "research-reading-v28"
    assert current.output["fomcPolicy"]["status"] == "unavailable"
    before = current.model_dump(mode="json")
    service = ReadingService(publisher)
    receipt = await service.capture(current, tenant_id="local", actor_id="qa")
    detail = await service.get(receipt.reading_id, "local")
    assert detail.artifact.request.model_dump(mode="json") == before
    assert current.model_dump(mode="json") == before
    assert js(current.inputs, module="reading_v28.js") == current.output


@pytest.mark.parametrize("field,value", [("fomcContext", None), ("fomcContextError", False)])
async def test_partial_optional_family_still_requires_an_explicit_paired_flag(
    publisher, field, value
):
    current = await capture_request(publisher, observed=False)
    current.inputs[field] = value
    with pytest.raises(ReadingError, match="research_reading_fomc_inputs_invalid") as failure:
        await ReadingService(publisher).capture(current, tenant_id="local", actor_id="qa")
    assert str(failure.value.__cause__) == "fomc_capture_flags_invalid"


@pytest.mark.parametrize(
    "version", ["research-reading-v26", "research-reading-v27", "research-reading-v28"]
)
@pytest.mark.parametrize("facts,prices", [(48, 4), (49, 4), (48, 5), (64, 8), (65, 8), (64, 9)])
def test_reference_budgets_are_versioned_without_changing_legacy_receipts(version, facts, prices):
    body = dict(
        reading_id="research-reading:" + "a" * 64,
        tenant_id="local",
        actor_id="qa",
        request_hash="a" * 64,
        asset="BTC",
        product="SPOT",
        recorded_at=KNOWN,
        as_of=KNOWN,
        reader_version=version,
        rule_digest="b" * 64,
        reading_document="c" * 64,
        price_snapshot_ids=[],
        fact_ids=[f"fact-{i}" for i in range(facts)],
        macro_price_snapshot_ids=["research-price:" + f"{i:064x}" for i in range(prices)],
        title="Fixture",
        availability="published",
    )
    valid = facts <= (64 if version != "research-reading-v26" else 48) and prices <= (
        8 if version != "research-reading-v26" else 4
    )
    if valid:
        assert (
            ReadingReceipt.model_validate(body).model_dump(mode="json")["fact_ids"]
            == body["fact_ids"]
        )
    else:
        with pytest.raises(ValidationError):
            ReadingReceipt.model_validate(body)


def framed_state(value, *, source=None):
    """Small valid dictionary envelope with a deliberately controlled policy frame."""
    fields = {name: source[name] if source is not None else None for name in FIELDS}
    fields["fomcContext"] = value
    keys = []

    def encode(item):
        if isinstance(item, list):
            return [encode(v) for v in item]
        if isinstance(item, dict):
            result = {}
            for key, child in item.items():
                if key not in keys:
                    keys.append(key)
                result[str(keys.index(key))] = encode(child)
            # JSON.stringify orders integer object keys numerically.
            return dict(sorted(result.items(), key=lambda pair: int(pair[0])))
        return item

    inner = dict(
        observations=None,
        capturePool=dict(
            schema_version="research-capture-json-pool-v2",
            fields=dict(observations={"$reading_ref": 0}),
            nodes=[encode(fields)],
            keys=keys,
        ),
    )
    text = json.dumps(inner, ensure_ascii=False, separators=(",", ":"))
    quoted = text.replace("~", "~~").replace("'", "~s").replace("\\", "~b").replace('"', "'")
    return {
        **(source or {}),
        **{k: None for k in FIELDS},
        "capturePool": dict(
            schema_version="research-capture-envelope-v5",
            payload=dict(
                encoding="json-quote-v1",
                chunks=[quoted[i : i + 60000] for i in range(0, len(quoted), 60000)],
            ),
        ),
    }


@pytest.mark.parametrize(
    "raw",
    [
        '{"value":"exact"}',
        '{"value":1,"value":2}',
        ' {"value":1}',
        "[" * 31 + "0" + "]" * 31,
        '{"value":1.5}',
        '{"__proto__":{}}',
    ],
)
def test_fomc_nested_json_keeps_canonical_depth_precision_and_key_guards(raw):
    quoted = raw.replace("~", "~~").replace("'", "~s").replace("\\", "~b").replace('"', "'")
    state = framed_state(
        dict(
            schema_version="research-fomc-json-v1",
            payload=dict(encoding="json-quote-v1", chunks=[quoted]),
        )
    )
    if raw == '{"value":"exact"}':
        assert expand_reading_inputs(state)["fomcContext"] == {"value": "exact"}
        assert js(
            state, function="expandReadingInputs", module="capture_v5.js"
        ) == expand_reading_inputs(state)
    else:
        with pytest.raises(ValueError):
            expand_reading_inputs(state)
        with pytest.raises(subprocess.CalledProcessError):
            js(state, function="expandReadingInputs", module="capture_v5.js")


@pytest.mark.parametrize("fault", ["extra", "encoding", "chunks", "oversize"])
def test_fomc_json_wrapper_cannot_bypass_transport_limits(fault):
    value = dict(
        schema_version="research-fomc-json-v1",
        payload=dict(encoding="json-quote-v1", chunks=["null"]),
    )
    if fault == "extra":
        value["extra"] = True
    elif fault == "encoding":
        value["payload"]["encoding"] = "unknown"
    elif fault == "chunks":
        value["payload"]["chunks"] = []
    else:
        value["payload"]["chunks"] = ["x" * 60001]
    state = framed_state(value)
    with pytest.raises(ValueError):
        expand_reading_inputs(state)
    with pytest.raises(subprocess.CalledProcessError):
        js(state, function="expandReadingInputs", module="capture_v5.js")
