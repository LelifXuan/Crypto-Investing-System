"""Typed ASGI requests execute the real frozen registry, job, archive and reader."""

from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from test_research_diagnostic_execution import completed_fixture_request, counts, request
from test_research_diagnostic_execution import context as execution_context

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_diagnostic_executions import make_diagnostic_execution_router
from app.services.research_archive_inventory import inventory_archive

BASE = "/api/v1/research"
START = BASE + "/historical-diagnostic-executions"


def test_canonical_router_exposes_execution_and_read_only_result_contracts():
    from app.main import app

    paths = app.openapi()["paths"]
    assert paths[START]["post"]["responses"]["202"]
    assert paths[START + "/{execution_id}"]["get"]
    assert paths[START + "/{execution_id}/report"]["get"]
    assert paths[START + "/{execution_id}/candidates"]["get"]
    assert paths[START + "/{execution_id}/candidates/{offset}"]["get"]
    assert paths[BASE + "/historical-diagnostics/{registration_id}/executions"]["get"]


@pytest.fixture
async def api(tmp_path):
    async with asynccontextmanager(execution_context.__wrapped__)(tmp_path) as values:
        pub, registry, domain, reader, clock = values
        selected, _, _ = await completed_fixture_request(pub)
        reg = await registry.register(selected, tenant_id="local", actor_id="analyst")

        class Workbench:
            publications = pub
            jobs = domain.jobs

        workbench = Workbench()
        app = FastAPI()
        app.include_router(
            make_diagnostic_execution_router(lambda: workbench, service_factory=lambda _: domain),
            prefix=BASE,
        )
        identity = dict(tenant="local", roles=["analyst"])
        app.dependency_overrides[get_current_user] = lambda: CurrentUser(
            user_id="analyst",
            tenant_id=identity["tenant"],
            username="researcher",
            roles=identity["roles"],
            is_active=True,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, pub, domain, reader, reg, identity, app, clock, tmp_path


async def published(api):
    client, _pub, domain, _reader, reg, _identity, _app, _clock, _path = api
    value = request(reg).model_dump(mode="json")
    response = await client.post(START, json=value)
    assert response.status_code == 202, response.text
    attempt = response.json()["attempt"]
    assert (await domain.jobs.wait(attempt["job_id"], timeout_seconds=30)).status == "success"
    return value, START + "/" + attempt["execution_id"]


async def test_http_report_summary_detail_history_and_full_archive_references(api):
    client, pub, _domain, _reader, reg, _identity, app, _clock, path = api
    value, url = await published(api)
    retry = await client.post(START, json=value)
    assert retry.status_code == 202 and retry.json()["status"] == "published"
    before = await counts(pub)
    status = (await client.get(url)).json()
    assert status["status"] == "published" and status["published_candidates"] == 216
    result = await client.get(url + "/report")
    assert result.status_code == 200, result.text
    assert result.json()["report"]["cohort"] == "retrospective_archive_prefix_not_pit"
    assert result.json()["report"]["authority"] == "none"
    page = await client.get(url + "/candidates", params=dict(limit=1))
    assert page.status_code == 200 and page.json()["next_offset"] == 1
    arm = page.json()["items"][0]["arms"][0]
    assert arm["status"] == "completed" and isinstance(arm["net_return_percent"], str)
    assert "events" not in arm
    detail = await client.get(url + "/candidates/0")
    assert detail.status_code == 200 and detail.json()["candidate"]["arms"][0]["events"]
    history = await client.get(BASE + f"/historical-diagnostics/{reg.registration_id}/executions")
    assert history.status_code == 200 and history.json()["total_attempts"] == 1
    assert history.json()["items"][0]["execution_id"] == status["attempt"]["execution_id"]
    assert await counts(pub) == before
    inventory = inventory_archive(path / "source.db", path / "documents")
    assert not inventory.issues, inventory.issues
    protected = {v.sha256 for v in inventory.objects if v.status == "protected"}
    assert status["attempt"]["implementation_document"] in protected
    assert len(protected) >= status["published_batches"] + 4
    paths = app.openapi()["paths"]
    assert len(paths) == 6
    schema = app.openapi()["components"]["schemas"]
    ref = paths[START]["post"]["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    input_schema = schema[ref.rsplit("/", 1)[-1]]
    assert input_schema["additionalProperties"] is False
    assert set(input_schema["properties"]) == {
        "request_id",
        "registration_id",
        "expected_execution_id",
    }


async def test_roles_and_tenants_cover_status_report_candidates_detail_and_history(api):
    client, pub, _domain, _reader, reg, identity, _app, _clock, _path = api
    value, url = await published(api)
    before = await counts(pub)
    identity["roles"] = ["viewer"]
    assert (await client.post(START, json=value)).status_code == 403
    paths = [
        url,
        url + "/report",
        url + "/candidates",
        url + "/candidates/0",
        BASE + f"/historical-diagnostics/{reg.registration_id}/executions",
    ]
    for path in paths:
        assert (await client.get(path)).status_code == 200, path
    identity["tenant"] = "foreign"
    for path in paths:
        assert (await client.get(path)).status_code == 404, path
    assert await counts(pub) == before


@pytest.mark.parametrize(
    "extra",
    [
        dict(net_return_percent="999"),
        dict(equity="10000"),
        dict(evaluated_at="2020-01-01T00:00:00Z"),
    ],
)
async def test_execution_inputs_reject_profit_account_or_backdated_clock(api, extra):
    client, pub, _domain, _reader, reg, _identity, _app, _clock, _path = api
    before = await counts(pub)
    response = await client.post(START, json=request(reg).model_dump(mode="json") | extra)
    assert response.status_code == 422 and await counts(pub) == before


async def test_corrupt_published_document_is_explicit_http_503_and_never_rebuilt(api):
    client, pub, _domain, reader, _reg, _identity, _app, _clock, _path = api
    _value, url = await published(api)
    identity = url.rsplit("/", 1)[-1]
    _, receipt = await reader.publication(identity, tenant_id="local")
    pub.documents._path(receipt.report_document).unlink()
    before = await counts(pub)
    result = await client.get(url + "/report")
    assert (
        result.status_code == 503
        and result.json()["detail"] == "diagnostic_execution_archive_unavailable"
    )
    assert await counts(pub) == before
