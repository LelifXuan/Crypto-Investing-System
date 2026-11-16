"""REST and OpenAPI checks for versioned experiment registration."""

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from test_research_experiment_registry import registry as registry
from test_research_experiment_registry import request as legacy_request
from test_research_opportunity_experiment_metrics import opportunity_registration
from test_research_strategy_sources import publications as publications

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_experiments import make_experiment_router


def request(**changes):
    return legacy_request(
        protocol=changes.pop("protocol", opportunity_registration().protocol), **changes
    )


async def test_new_public_registration_does_not_accept_legacy_risk_protocol(api):
    client, _, _, _, _ = api
    response = await client.post("experiments", json=legacy_request().model_dump(mode="json"))
    assert response.status_code == 422


@pytest.fixture
async def api(registry):
    service, clock = registry

    class Workbench:
        publications = SimpleNamespace(database=service.database)

    workbench = Workbench()
    app = FastAPI()
    app.include_router(
        make_experiment_router(lambda: workbench, service_factory=lambda _: service),
        prefix="/api/v1/research",
    )
    identity = {"tenant": "a", "roles": ["analyst"]}
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="researcher",
        tenant_id=identity["tenant"],
        username="user",
        roles=identity["roles"],
        is_active=True,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/research"
    ) as client:
        yield client, service, clock, identity, app


async def test_registry_read_paging_schema_and_retry(api):
    client, _, _, _, app = api
    body = request().model_dump(mode="json")
    response = await client.post("experiments", json=body)
    assert response.status_code == 201, response.text
    record = response.json()
    assert record["protocol"]["costs"]["round_trip_rate"] == "0.01"
    assert record["protocol"]["authority"] == "none"
    assert (await client.post("experiments", json=body)).json() == record
    assert (await client.get("experiments/" + record["registration_id"])).json() == record
    path = f"experiment-campaigns/{body['protocol']['campaign_id']}/registrations"
    page = await client.get(path)
    assert page.status_code == 200 and page.json()["items"] == [record]
    assert page.json()["snapshot_registration_id"] == record["registration_id"]
    assert page.json()["total_registered_attempts"] == 1
    assert (await client.get(path, params={"limit": 51})).status_code == 422
    schema = app.openapi()
    assert len(schema["paths"]) == 3
    for suffix in ("Input", "Output"):
        cost_schema = schema["components"]["schemas"]["StrategyAggregateCost-" + suffix]
        assert cost_schema["properties"]["version"]["const"] == "aggregate-round-trip-cost-v1"
    assert (
        schema["components"]["schemas"]["StrategyAggregateCost-Output"]["properties"][
            "round_trip_rate"
        ]["type"]
        == "string"
    )


async def test_roles_tenant_and_claimed_profit_inputs_are_checked(api):
    client, _, _, identity, _ = api
    body = request().model_dump(mode="json")
    identity["roles"] = ["viewer"]
    assert (await client.post("experiments", json=body)).status_code == 403
    identity["roles"] = ["analyst"]
    record = (await client.post("experiments", json=body)).json()
    identity["roles"] = ["viewer"]
    assert (await client.get("experiments/" + record["registration_id"])).status_code == 200
    identity["tenant"] = "b"
    assert (await client.get("experiments/" + record["registration_id"])).status_code == 404
    identity["roles"] = ["analyst"]
    forged = body | {"net_pnl_scenario": "1000000"}
    assert (await client.post("experiments", json=forged)).status_code == 422
    body["protocol"]["costs"]["round_trip_rate"] = 0.01
    assert (await client.post("experiments", json=body)).status_code == 422


async def test_cutoff_and_conflict_failures_are_explicit(api):
    client, _, clock, _, _ = api
    body = request().model_dump(mode="json")
    record = (await client.post("experiments", json=body)).json()
    path = "experiments/" + record["registration_id"]
    naive = await client.get(path, params={"as_of": "2026-03-03T00:00:00"})
    assert (
        naive.status_code == 422 and naive.json()["detail"] == "experiment_cutoff_requires_timezone"
    )
    future = await client.get(path, params={"as_of": clock["now"].replace(year=2027).isoformat()})
    assert future.status_code == 422 and future.json()["detail"] == "experiment_cutoff_not_known"
    conflict = await client.post("experiments", json=body | {"reason": "Changed retry"})
    assert (
        conflict.status_code == 409
        and conflict.json()["detail"] == "experiment_idempotency_conflict"
    )
