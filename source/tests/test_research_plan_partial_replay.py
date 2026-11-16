"""The first post-recording close is usable; earlier extrema are not trades."""

import hashlib
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_research_plans import BASE, bar, publish
from test_research_plans import plans as plans
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.schemas.research import ResearchHistory, ResearchSeries
from app.schemas.research_plan import ResearchPlanWrite
from app.services.research_plan_replay import replay_plan

V1, V2 = "research-plan-conditions-v1", "research-plan-conditions-v2"


def request_with(request, **terms):
    body = request.model_dump(mode="json")
    body["request_id"] = str(uuid4())
    body["terms"].update(
        rule_version=V2,
        trigger={"kind": "close_above", "price": "110"},
        invalidation={"kind": "close_below", "price": "90"},
    )
    body["terms"].update(terms)
    return ResearchPlanWrite.model_validate(body)


def history(rows):
    return ResearchHistory(
        series=ResearchSeries(asset="BTC", product="SPOT", timeframe="4h"),
        candles=rows,
        received_at=BASE + timedelta(days=1),
        source_url="https://www.okx.com/api/v5/market/history-candles",
    )


async def test_v2_first_close_is_observed_and_v1_result_is_unchanged(plans):
    service, request = plans
    revision = await service.write(request_with(request), tenant_id="local", actor_id="author")
    source = history([bar(BASE, close="110", high="115")])
    result = replay_plan(revision, "fixture", source, BASE + timedelta(hours=4))
    assert result.rule_version == V2 and result.state == "trigger_observed"
    assert result.expected_bars == result.evaluated_bars == 1
    assert [event.kind for event in result.events] == ["trigger"]
    assert result.events[0].observed_at_ms == source.candles[0].ts_open + 14400000
    assert not result.events[0].execution_time_known
    legacy = await service.write(request, tenant_id="local", actor_id="author")
    old = replay_plan(legacy, "fixture", source, BASE + timedelta(hours=4))
    assert old.rule_version == V1 and old.evaluated_bars == old.expected_bars == 0
    assert old.state == "awaiting_trigger" and old.events == ()
    assert old.notes == (
        "conditions_only_no_orders_or_actual_returns",
        "fees_funding_slippage_not_evaluated",
        "initial_partial_bar_excluded",
    )


@pytest.mark.parametrize(
    "trigger,invalidation,close,high,low,state,uncertain",
    [
        ("touch_above", "close_below", "100", "115", "95", "ambiguous", "trigger"),
        ("close_above", "touch_below", "110", "115", "85", "ambiguous", "invalidation"),
        ("touch_above", "touch_below", "100", "115", "85", "ambiguous", "both"),
        ("touch_above", "close_below", "85", "115", "80", "ambiguous", "trigger"),
        ("touch_above", "touch_below", "110", "115", "95", "trigger_observed", None),
        ("touch_above", "touch_below", "85", "105", "80", "invalidation_before_trigger", None),
        ("touch_above", "touch_below", "100", "105", "95", "awaiting_trigger", None),
        ("close_above", "close_below", "100", "115", "85", "awaiting_trigger", None),
    ],
)
async def test_partial_touch_uses_three_valued_evidence(
    plans, trigger, invalidation, close, high, low, state, uncertain
):
    service, request = plans
    terms = request_with(
        request,
        trigger={"kind": trigger, "price": "110"},
        invalidation={"kind": invalidation, "price": "90"},
    )
    revision = await service.write(terms, tenant_id="local", actor_id="author")
    result = replay_plan(
        revision,
        "fixture",
        history([bar(BASE, close=close, high=high, low=low)]),
        BASE + timedelta(hours=4),
    )
    assert result.state == state and result.data_status == "complete_closed_intervals"
    if uncertain:
        assert [event.kind for event in result.events] == ["initial_partial_bar_uncertain"]
        names = ["trigger", "invalidation"] if uncertain == "both" else [uncertain]
        assert all(
            f"initial_partial_bar_{name}_touch_time_unknown" in result.notes for name in names
        )
        assert all(event.kind not in {"trigger", "invalidation"} for event in result.events)
    assert result.execution_evaluation == "not_evaluated_no_fills_or_fee_model"


@pytest.mark.parametrize(
    "kind,close,state",
    [("close_below", "90", "trigger_observed"), ("touch_below", "100", "ambiguous")],
)
async def test_short_partial_bar_is_symmetric(plans, kind, close, state):
    service, request = plans
    terms = request_with(
        request,
        direction="short",
        trigger={"kind": kind, "price": "90"},
        invalidation={"kind": "close_above", "price": "110"},
    )
    revision = await service.write(terms, tenant_id="local", actor_id="author")
    result = replay_plan(
        revision,
        "fixture",
        history([bar(BASE, close=close, high="105", low="85")]),
        BASE + timedelta(hours=4),
    )
    assert result.state == state


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(microseconds=1), timedelta(hours=4)])
async def test_creation_boundaries_never_reuse_a_close_at_creation(plans, offset):
    service, request = plans
    service.clock = lambda: BASE + offset
    revision = await service.write(request_with(request), tenant_id="local", actor_id="author")
    source = history(
        [bar(BASE, close="110", high="115"), bar(BASE + timedelta(hours=4), high="105")]
    )
    result = replay_plan(revision, "fixture", source, BASE + timedelta(hours=8))
    assert result.expected_bars == (1 if offset == timedelta(hours=4) else 2)
    assert result.state == (
        "awaiting_trigger" if offset == timedelta(hours=4) else "trigger_observed"
    )


@pytest.mark.parametrize("end_kind", ["as_of", "expiry", "successor", "manual_close"])
async def test_partial_close_after_version_cutoff_is_never_used(plans, end_kind):
    service, request = plans
    terms = request_with(
        request, **({"expires_at": BASE + timedelta(hours=2)} if end_kind == "expiry" else {})
    )
    revision = await service.write(terms, tenant_id="local", actor_id="author")
    if end_kind == "manual_close":
        closing = terms.model_copy(
            update={
                "request_id": uuid4(),
                "expected_revision_id": revision.revision_id,
                "status": "closed",
            }
        )
        revision = await service.write(
            closing, tenant_id="local", actor_id="author", plan_id=revision.plan_id
        )
    result = replay_plan(
        revision,
        "fixture",
        history([bar(BASE, close="110", high="115")]),
        BASE + timedelta(hours=2 if end_kind == "as_of" else 8),
        BASE + timedelta(hours=2) if end_kind == "successor" else None,
    )
    assert result.events == () and result.expected_bars == result.evaluated_bars == 0
    assert "initial_partial_bar_not_closed_by_cutoff" in result.notes


async def test_initial_gap_and_unknown_touch_cannot_be_healed_by_later_bars(plans):
    service, request = plans
    revision = await service.write(
        request_with(request, trigger={"kind": "touch_above", "price": "110"}),
        tenant_id="local",
        actor_id="author",
    )
    later = bar(BASE + timedelta(hours=4), close="85", high="105", low="80")
    missing = replay_plan(revision, "fixture", history([later]), BASE + timedelta(hours=8))
    assert missing.state == "insufficient_data" and missing.evaluated_bars == 0
    unknown = replay_plan(
        revision, "fixture", history([bar(BASE), later]), BASE + timedelta(hours=8)
    )
    assert unknown.state == "ambiguous" and len(unknown.events) == 1
    assert unknown.events[0].kind == "initial_partial_bar_uncertain"


async def test_rule_omission_keeps_original_v1_hash_and_retry_identity(plans):
    service, request = plans
    body = request.model_dump(mode="json")
    body["terms"].pop("rule_version")
    parsed = ResearchPlanWrite.model_validate(body)
    payload = parsed.model_dump(mode="json")
    payload["evidence"].pop("level_references", None)
    payload["evidence"].pop("reading_id", None)
    expected = hashlib.sha256(
        json.dumps(
            {"plan_id": None, "request": payload}, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    first = await service.write(parsed, tenant_id="local", actor_id="author")
    assert first.request.terms.rule_version == V1 and first.request_hash == expected
    assert await service.write(request, tenant_id="local", actor_id="author") == first
    body["terms"]["rule_version"] = "unknown-future-rule"
    with pytest.raises(ValidationError):
        ResearchPlanWrite.model_validate(body)


async def test_v2_rest_replay_and_openapi_preserve_rule_identity(api, monkeypatch):
    from test_research_plans import write_request

    from app.api.v1.endpoints import research_plans
    from app.services.research_plans import ResearchPlanService

    client, workbench, app = api
    day, _ = await publish(workbench.publications, timeframe="1d")
    four, _ = await publish(workbench.publications)
    service = ResearchPlanService(
        workbench.publications, clock=lambda: BASE + timedelta(minutes=15)
    )
    monkeypatch.setattr(research_plans, "ResearchPlanService", lambda publications: service)
    request = request_with(write_request([day.snapshot_id, four.snapshot_id]))
    created = await client.post("/api/v1/research/plans", json=request.model_dump(mode="json"))
    assert created.status_code == 201, created.text
    revision = created.json()
    snapshot, _ = await publish(
        workbench.publications,
        at=BASE + timedelta(hours=4),
        bars=[bar(BASE, close="110", high="115")],
    )
    service.clock = lambda: BASE + timedelta(hours=4)
    replay = await client.post(
        f"/api/v1/research/plan-revisions/{revision['revision_id']}/replay",
        json={"price_snapshot_id": snapshot.snapshot_id},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["rule_version"] == V2 and replay.json()["state"] == "trigger_observed"
    assert (
        await client.get(f"/api/v1/research/plan-revisions/{revision['revision_id']}")
    ).json() == revision
    spec = app.openapi()["components"]["schemas"]
    versions = [
        schema["properties"]["rule_version"]
        for schema in spec.values()
        if "rule_version" in schema.get("properties", {})
    ]
    assert any(item.get("enum") == [V1, V2] and item.get("default") == V1 for item in versions)
