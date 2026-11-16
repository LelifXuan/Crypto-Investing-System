"""Public result/report REST contracts, permissions and original-report recovery."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from test_research_experiment_reports import request as report_request
from test_research_experiment_results import opportunity as opportunity
from test_research_experiment_results import paired as paired
from test_research_experiment_results import publications as publications
from test_research_experiment_results import registered_inputs as registered_inputs
from test_research_experiment_results import request as evaluation_request
from test_research_experiment_results import results as results

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints.research_experiment_results import make_experiment_result_router


@pytest.fixture
async def api(results):
    service, manifest, selection, _, _ = results

    class Workbench:
        publications = SimpleNamespace(database=service.database)

    workbench = Workbench()
    app = FastAPI()
    app.include_router(
        make_experiment_result_router(lambda: workbench, result_factory=lambda _: service),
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
        yield client, manifest, selection, identity, app


async def test_roles_retry_and_read_only_report_survives_later_results(api):
    client, manifest, selection, identity, _ = api
    report_body = report_request(manifest.registration_id).model_dump(mode="json")
    reply = await client.post("experiment-reports", json=report_body)
    assert reply.status_code == 201, reply.text
    missing = reply.json()
    assert missing["evaluated_opportunities"] == 0
    body = evaluation_request(manifest, selection).model_dump(mode="json")
    identity["roles"] = ["viewer"]
    assert (await client.post("experiment-evaluations", json=body)).status_code == 403
    identity["roles"] = ["analyst"]
    reply = await client.post("experiment-evaluations", json=body)
    assert reply.status_code == 201, reply.text
    result = reply.json()
    assert (await client.post("experiment-evaluations", json=body)).json() == result
    identity["roles"] = ["viewer"]
    assert (await client.get("experiment-evaluations/" + result["evaluation_id"])).json() == result
    history = await client.get(
        "experiment-opportunities/" + manifest.opportunity_id + "/evaluations"
    )
    assert history.json()["items"] == [result]
    assert (await client.get("experiment-reports/" + missing["report_id"])).json() == missing
    identity["roles"] = ["analyst"]
    latest = (
        await client.post(
            "experiment-reports",
            json=report_request(manifest.registration_id).model_dump(mode="json"),
        )
    ).json()
    assert latest["evaluated_opportunities"] == 1
    assert latest["bindings"][0]["evaluation_id"] == result["evaluation_id"]


async def test_tenant_scope_and_no_caller_chosen_profit_or_sample_subset(api):
    client, manifest, selection, identity, _ = api
    body = evaluation_request(manifest, selection).model_dump(mode="json")
    result = (await client.post("experiment-evaluations", json=body)).json()
    identity["tenant"] = "b"
    assert (
        await client.get("experiment-evaluations/" + result["evaluation_id"])
    ).status_code == 404
    identity["tenant"] = "a"
    assert (
        await client.post("experiment-evaluations", json=body | {"net_return_percent": "1000"})
    ).status_code == 422
    report = report_request(manifest.registration_id).model_dump(mode="json")
    assert (
        await client.post("experiment-reports", json=report | {"evaluation_ids": []})
    ).status_code == 422
    assert (
        await client.get(
            "experiment-evaluations/" + result["evaluation_id"], params={"as_of": "2026-01-01"}
        )
    ).status_code == 422


async def test_openapi_accepts_only_source_ids_and_frozen_report_request(api):
    _, _, _, _, app = api
    schema = app.openapi()
    assert len(schema["paths"]) == 6
    models = schema["components"]["schemas"]
    request = models["ExperimentReportWrite"]
    assert set(request["properties"]) == {"request_id", "registration_id", "reason"}
    assert request["additionalProperties"] is False
    assert "rows" not in models["ExperimentEvaluationWrite"]["properties"]


async def test_public_report_history_pins_snapshot_and_enforces_roles_and_tenant(api):
    client, manifest, _, identity, _ = api
    path = "experiments/" + manifest.registration_id + "/reports"
    assert (await client.get(path)).json()["items"] == []
    first = (
        await client.post(
            "experiment-reports",
            json=report_request(manifest.registration_id).model_dump(mode="json"),
        )
    ).json()
    second = (
        await client.post(
            "experiment-reports",
            json=report_request(manifest.registration_id).model_dump(mode="json"),
        )
    ).json()
    page = (await client.get(path, params={"limit": 1})).json()
    assert page["items"] == [second] and page["total_reports"] == 2
    await client.post(
        "experiment-reports", json=report_request(manifest.registration_id).model_dump(mode="json")
    )
    identity["roles"] = ["viewer"]
    old_page = await client.get(
        path,
        params={
            "as_of": page["as_of"],
            "snapshot_id": page["snapshot_report_id"],
            "cursor": page["next_cursor"],
            "limit": 1,
        },
    )
    assert old_page.status_code == 200
    assert old_page.json()["items"] == [first] and old_page.json()["total_reports"] == 2
    assert (await client.get(path, params={"cursor": page["next_cursor"]})).status_code == 422
    assert (await client.get(path, params={"limit": 51})).status_code == 422
    assert (
        await client.post(
            "experiment-reports",
            json=report_request(manifest.registration_id).model_dump(mode="json"),
        )
    ).status_code == 403
    identity["tenant"] = "b"
    assert (await client.get(path)).status_code == 404


async def test_source_failure_cannot_erase_retry_receipt_and_has_explicit_error(
    api, results, monkeypatch
):
    client, manifest, selection, _, _ = api
    service = results[0]
    body = evaluation_request(manifest, selection).model_dump(mode="json")
    accepted = await client.post("experiment-evaluations", json=body)
    assert accepted.status_code == 201
    monkeypatch.setattr(
        service.strategies.publications,
        "snapshot",
        AsyncMock(side_effect=OSError("private archive path")),
    )
    assert (await client.post("experiment-evaluations", json=body)).json() == accepted.json()
    failed = await client.post(
        "experiment-evaluations",
        json=body
        | {"request_id": str(uuid4()), "expected_evaluation_id": accepted.json()["evaluation_id"]},
    )
    assert failed.status_code == 503
    assert failed.json() == {"detail": "experiment_result_archive_unavailable"}
    assert (
        await client.get("experiment-evaluations/" + accepted.json()["evaluation_id"])
    ).json() == accepted.json()


def test_main_research_router_publishes_all_six_typed_result_report_paths():
    from app.api.v1.endpoints.research import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    paths = app.openapi()["paths"]
    expected = {
        "/experiment-evaluations": "post",
        "/experiment-evaluations/{evaluation_id}": "get",
        "/experiment-opportunities/{opportunity_id}/evaluations": "get",
        "/experiment-reports": "post",
        "/experiment-reports/{report_id}": "get",
        "/experiments/{registration_id}/reports": "get",
    }
    for suffix, method in expected.items():
        operation = paths["/api/v1/research" + suffix][method]
        assert (
            "$ref"
            in operation["responses"]["201" if method == "post" else "200"]["content"][
                "application/json"
            ]["schema"]
        )
