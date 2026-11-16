"""Typed HTTP writes, tenant/role boundaries and read-only fixed-cutoff queries."""

from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from test_research_diagnostic_registry import context as registry_context
from test_research_diagnostic_registry import request, row_count

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_diagnostics import make_diagnostic_router


def test_canonical_router_registers_the_typed_diagnostic_surface():
    from app.main import app

    paths = app.openapi()["paths"]
    base = "/api/v1/research"
    assert "post" in paths[base + "/historical-diagnostics"]
    assert "get" in paths[base + "/historical-diagnostics/{registration_id}"]
    assert "get" in paths[base + "/historical-diagnostic-campaigns/{campaign_id}/registrations"]


@pytest.fixture
async def api(tmp_path):
    async with asynccontextmanager(registry_context.__wrapped__)(tmp_path) as values:
        pub, domain, clock = values

        class Workbench:
            publications = pub

        workbench = Workbench()
        app = FastAPI()
        app.include_router(
            make_diagnostic_router(lambda: workbench, service_factory=lambda _: domain),
            prefix="/api/v1/research",
        )
        identity = dict(tenant="local", roles=["analyst"])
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
            yield client, pub, domain, identity, await request(pub), app, clock


async def test_post_exact_retry_get_history_and_openapi_are_typed_without_read_writes(api):
    client, pub, _domain, _identity, selected, app, _clock = api
    prefix = "/api/v1/research"
    posted = await client.post(
        prefix + "/historical-diagnostics", json=selected.model_dump(mode="json")
    )
    assert posted.status_code == 201, posted.text
    original = posted.json()
    assert original["point_in_time_claim"] is False and original["authority"] == "none"
    assert all(v["status"] == "verified" for v in original["inputs"]["receipts"])
    assert await row_count(pub) == 1
    retry = await client.post(
        prefix + "/historical-diagnostics", json=selected.model_dump(mode="json")
    )
    assert retry.status_code == 201 and retry.json() == original
    response = await client.get(prefix + "/historical-diagnostics/" + original["registration_id"])
    assert response.status_code == 200 and response.json() == original
    history = await client.get(
        prefix + f"/historical-diagnostic-campaigns/{selected.protocol.campaign_id}/registrations"
    )
    assert history.status_code == 200 and history.json()["items"] == [original]
    assert await row_count(pub) == 1
    paths = app.openapi()["paths"]
    assert len(paths) == 3
    schema = app.openapi()["components"]["schemas"]
    assert schema["DiagnosticRegistration"]["properties"]["point_in_time_claim"]["const"] is False
    reference = paths[prefix + "/historical-diagnostics"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["$ref"]
    input_name = reference.rsplit("/", 1)[-1]
    assert input_name.startswith("DiagnosticRegistrationWrite")
    assert schema[input_name]["additionalProperties"] is False
    assert isinstance(original["request"]["protocol"]["costs"]["round_trip_rate"], str)


async def test_role_and_tenant_boundaries_do_not_expose_registered_data(api):
    client, pub, _domain, identity, selected, _app, _clock = api
    path = "/api/v1/research/historical-diagnostics"
    posted = (await client.post(path, json=selected.model_dump(mode="json"))).json()
    identity["roles"] = ["viewer"]
    assert (await client.post(path, json=selected.model_dump(mode="json"))).status_code == 403
    assert (await client.get(path + "/" + posted["registration_id"])).status_code == 200
    identity["tenant"] = "foreign"
    assert (await client.get(path + "/" + posted["registration_id"])).status_code == 404
    history = await client.get(
        f"/api/v1/research/historical-diagnostic-campaigns/{selected.protocol.campaign_id}/registrations"
    )
    assert history.status_code == 200 and history.json()["items"] == []
    identity["roles"] = []
    assert (await client.get(path + "/" + posted["registration_id"])).status_code == 403
    assert await row_count(pub) == 1


@pytest.mark.parametrize("field", ["net_return_percent", "equity", "source_cutoff", "lower"])
async def test_public_post_rejects_uploaded_profit_account_clock_and_geometry(api, field):
    client, pub, _domain, _identity, selected, _app, _clock = api
    body = selected.model_dump(mode="json") | {field: "1"}
    response = await client.post("/api/v1/research/historical-diagnostics", json=body)
    assert response.status_code == 422 and await row_count(pub) == 0


async def test_conflict_unknown_clock_and_invalid_cursor_errors_are_explicit(api):
    client, pub, _domain, _identity, selected, _app, _clock = api
    base = "/api/v1/research/historical-diagnostics"
    original = (await client.post(base, json=selected.model_dump(mode="json"))).json()
    body = selected.model_dump(mode="json")
    body["protocol"]["direction"] = "short"
    response = await client.post(base, json=body)
    assert (
        response.status_code == 409
        and response.json()["detail"] == "diagnostic_idempotency_conflict"
    )
    response = await client.get(
        base + "/" + original["registration_id"], params=dict(as_of="2099-01-01T00:00:00Z")
    )
    assert (
        response.status_code == 422 and response.json()["detail"] == "diagnostic_cutoff_not_known"
    )
    response = await client.get(
        f"/api/v1/research/historical-diagnostic-campaigns/{selected.protocol.campaign_id}/registrations",
        params=dict(cursor=original["registration_id"]),
    )
    assert response.status_code == 422 and "requires_cutoff" in response.json()["detail"]
    assert await row_count(pub) == 1
