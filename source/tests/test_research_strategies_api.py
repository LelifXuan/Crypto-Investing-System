"""REST schema, authorization, tenancy and explicit research-only side effects."""

from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from test_research_strategies import count
from test_research_strategies import registered_inputs as registered_inputs
from test_research_strategy_sources import publications as publications

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_strategies import make_strategy_router


@pytest.fixture
async def strategy_api(registered_inputs):
    domain, terms, time = registered_inputs

    class Workbench:
        publications = domain.publications

    workbench = Workbench()
    app = FastAPI()
    app.include_router(
        make_strategy_router(lambda: workbench, service_factory=lambda _: domain),
        prefix="/api/v1/research",
    )
    identity = {"tenant": "alpha", "roles": ["analyst"]}
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="author",
        tenant_id=identity["tenant"],
        username="researcher",
        roles=identity["roles"],
        is_active=True,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, domain, terms, time, identity, app


async def test_proposal_register_revise_close_openapi_and_no_read_writes(strategy_api):
    client, domain, terms, _, _, app = strategy_api
    prefix = "/api/v1/research"
    metadata = await client.post(
        prefix + "/strategy-instrument", json=terms.instrument.model_dump(mode="json")
    )
    assert metadata.status_code == 200 and metadata.json()["status"] == "available"
    lookup = terms.instrument.model_dump(mode="json")
    lookup.pop("catalog_document_sha256")
    lookup["source_attempt_ids"] = [lookup.pop("source_attempt_id")]
    discovery = await client.post(prefix + "/strategy-instrument/lookup", json=lookup)
    assert discovery.status_code == 200
    assert discovery.json()["projection"] == metadata.json()
    assert discovery.json()["execution_authority"] == "none"
    unavailable = await client.post(
        prefix + "/strategy-instrument/lookup", json=lookup | {"source_attempt_ids": []}
    )
    assert unavailable.json()["status"] == "unavailable"
    assert unavailable.json()["projection"] is None
    preview = await client.post(prefix + "/strategy-proposals", json=terms.model_dump(mode="json"))
    assert preview.status_code == 200 and preview.json()["status"] == "ready_for_market_scenario"
    assert preview.json()["execution_authority"] == "none" and await count(domain) == 0
    body = dict(
        request_id=str(uuid4()),
        reason="Register research strategy",
        terms=terms.model_dump(mode="json"),
    )
    response = await client.post(prefix + "/strategies", json=body)
    assert response.status_code == 201, response.text
    first = response.json()
    assert first["proposal"] == preview.json()
    assert isinstance(first["proposal"]["sizing"]["quantity"], str)
    assert (await client.post(prefix + "/strategies", json=body)).json() == first
    strategy_id, revision_id = first["strategy_id"], first["revision_id"]
    listing = await client.get(prefix + "/strategies", params=dict(asset="BTC"))
    assert listing.status_code == 200 and listing.json()["items"] == [first]
    assert (await client.get(prefix + f"/strategy-revisions/{revision_id}")).json() == first
    body.update(
        request_id=str(uuid4()),
        expected_revision_id=revision_id,
        reason="Append a new hypothesis version",
    )
    response = await client.post(prefix + f"/strategies/{strategy_id}/revisions", json=body)
    assert response.status_code == 201, response.text
    second = response.json()
    response = await client.post(
        prefix + f"/strategies/{strategy_id}/close",
        json=dict(
            request_id=str(uuid4()),
            expected_revision_id=second["revision_id"],
            reason="End entry eligibility",
        ),
    )
    assert response.status_code == 201, response.text
    closed = response.json()
    assert closed["status"] == "closed" and closed["proposal_hash"] == second["proposal_hash"]
    assert (await client.get(prefix + f"/strategies/{strategy_id}/revisions")).json() == [
        closed,
        second,
        first,
    ]
    assert await count(domain) == 3
    schema = app.openapi()
    paths = schema["paths"]
    assert prefix + "/strategy-proposals" in paths
    assert prefix + "/strategy-instrument/lookup" in paths
    assert prefix + "/strategies/{strategy_id}/close" in paths
    assert prefix + "/strategy-revisions/{revision_id}/replay" in paths
    input_ref = paths[prefix + "/strategies"]["post"]["requestBody"]["content"]["application/json"][
        "schema"
    ]["$ref"]
    input_name = input_ref.rsplit("/", 1)[-1]
    assert input_name.startswith("ResearchStrategyWrite")
    assert "terms" in schema["components"]["schemas"][input_name]["required"]
    assert (
        schema["components"]["schemas"]["ResearchStrategyProposal"]["properties"][
            "execution_authority"
        ]["const"]
        == "none"
    )


async def test_aggregate_default_cost_replay_and_old_revision_hashes_coexist(strategy_api):
    client, _, terms, _, _, _ = strategy_api
    prefix = "/api/v1/research"
    body = dict(
        request_id=str(uuid4()), reason="Old itemized cost", terms=terms.model_dump(mode="json")
    )
    legacy = (await client.post(prefix + "/strategies", json=body)).json()
    aggregate = terms.model_dump(mode="json")
    aggregate["costs"] = dict(
        version="aggregate-round-trip-cost-v1",
        basis="round_trip_entry_notional",
        round_trip_rate="0.01",
    )
    preview = await client.post(prefix + "/strategy-proposals", json=aggregate)
    assert preview.status_code == 200 and preview.json()["status"] == "ready_for_market_scenario"
    assert preview.json()["sizing"]["formula_version"] == "linear-aggregate-cost-risk-reserve-v1"
    body.update(
        request_id=str(uuid4()),
        expected_revision_id=legacy["revision_id"],
        terms=aggregate,
        reason="Use one bundled round-trip assumption",
    )
    response = await client.post(
        prefix + f"/strategies/{legacy['strategy_id']}/revisions", json=body
    )
    assert response.status_code == 201, response.text
    revision = response.json()
    assert (
        await client.get(prefix + f"/strategy-revisions/{legacy['revision_id']}")
    ).json() == legacy
    replay = await client.post(
        prefix + f"/strategy-revisions/{revision['revision_id']}/replay",
        json=dict(
            evaluation_snapshot_id=aggregate["sources"]["snapshot_id"],
            as_of=aggregate["sources"]["as_of"],
        ),
    )
    assert replay.status_code == 200, replay.text
    result = replay.json()["simulation"]
    assert result["version"] == "aggregate-strategy-simulation-v1"
    assert result["aggregate_cost_scenario"] == "0" and result["fees_scenario"] is None
    assert result["net_pnl_scenario"] is None and result["actual_pnl_evaluation"] == "not_evaluated"


async def test_roles_tenant_hiding_invalid_decimal_and_naive_cutoff(strategy_api):
    client, domain, terms, _, identity, _ = strategy_api
    prefix = "/api/v1/research"
    body = dict(request_id=str(uuid4()), reason="Register", terms=terms.model_dump(mode="json"))
    first = (await client.post(prefix + "/strategies", json=body)).json()
    identity.update(tenant="beta", roles=["viewer"])
    assert not (await client.get(prefix + "/strategies", params=dict(asset="BTC"))).json()["items"]
    assert (
        await client.get(prefix + f"/strategy-revisions/{first['revision_id']}")
    ).status_code == 404
    assert (await client.post(prefix + "/strategies", json=body)).status_code == 403
    assert (
        await client.post(prefix + "/strategy-proposals", json=terms.model_dump(mode="json"))
    ).status_code == 200
    identity.update(tenant="alpha", roles=["analyst"])
    invalid = terms.model_dump(mode="json")
    invalid["risk_budget"]["equity"] = 10000.25
    response = await client.post(prefix + "/strategy-proposals", json=invalid)
    assert response.status_code == 422
    invalid = terms.model_dump(mode="json")
    invalid["sources"]["atr"] = "1"
    assert (await client.post(prefix + "/strategy-proposals", json=invalid)).status_code == 422
    response = await client.get(
        prefix + "/strategies", params=dict(asset="BTC", as_of="2026-10-20T00:15:00")
    )
    assert (
        response.status_code == 422
        and response.json()["detail"] == "strategy_cutoff_requires_timezone"
    )
    assert await count(domain) == 1


async def test_cold_source_is_explicit_and_cannot_be_registered_as_valid_evidence(strategy_api):
    client, domain, terms, _, _, _ = strategy_api
    body = terms.model_dump(mode="json")
    body["sources"]["snapshot_id"] = "research-price:" + "e" * 64
    preview = await client.post("/api/v1/research/strategy-proposals", json=body)
    assert preview.status_code == 200
    assert preview.json()["status"] == "source_unavailable"
    assert preview.json()["system_availability"] == "unavailable"
    assert preview.json()["levels"] is None and preview.json()["sizing"]["quantity"] is None
    response = await client.post(
        "/api/v1/research/strategies",
        json=dict(
            request_id=str(uuid4()),
            reason="Unavailable source must not become evidence",
            terms=body,
        ),
    )
    assert response.status_code == 409 and await count(domain) == 0


async def test_replay_rest_preserves_decimal_results_and_actual_pnl_label(strategy_api):
    from test_research_strategy_revision_replay import evaluation

    from app.schemas.research_strategy import ResearchStrategyRevision

    client, domain, terms, time, identity, _ = strategy_api
    response = await client.post(
        "/api/v1/research/strategies",
        json=dict(
            request_id=str(uuid4()),
            reason="Register before result window",
            terms=terms.model_dump(mode="json"),
        ),
    )
    assert response.status_code == 201, response.text
    revision = ResearchStrategyRevision.model_validate(response.json())
    snapshot = await evaluation(domain, revision)
    time["now"] = snapshot.published_at
    body = dict(evaluation_snapshot_id=snapshot.snapshot_id, as_of=time["now"].isoformat())
    path = f"/api/v1/research/strategy-revisions/{revision.revision_id}/replay"
    result = await client.post(path, json=body)
    assert result.status_code == 200, result.text
    simulation = result.json()["simulation"]
    assert simulation["state"] == "completed" and isinstance(simulation["net_pnl_scenario"], str)
    assert Decimal(simulation["net_pnl_scenario"]) > 0
    assert simulation["actual_pnl_evaluation"] == "not_evaluated"
    assert simulation["execution_authority"] == "none" and await count(domain) == 1
    identity.update(tenant="foreign", roles=["viewer"])
    assert (await client.post(path, json=body)).status_code == 404
