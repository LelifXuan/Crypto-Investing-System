"""REST roles, bounded capture, exact replay input and tenant isolation."""

from test_research_publication import publisher as publisher
from test_research_readings import capture_request
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user


async def test_reading_rest_exact_capture_get_retry_roles_scope_openapi(api):
    client, workbench, app = api
    body = (await capture_request(workbench.publications)).model_dump(mode="json")
    rules = await client.get("/api/v1/research/reading-rules")
    assert rules.status_code == 200 and rules.json()["rule_digest"] == body["rule_digest"]
    created = await client.post("/api/v1/research/readings", json=body)
    assert created.status_code == 201, created.text
    receipt = created.json()
    assert receipt["verification"] == "immutable_inputs_verified_browser_output_captured"
    assert (await client.post("/api/v1/research/readings", json=body)).json() == receipt
    detail = (await client.get(f"/api/v1/research/readings/{receipt['reading_id']}")).json()
    assert detail["artifact"]["request"] == body
    assert detail["artifact"]["rules"] == rules.json()
    assert (await client.get("/api/v1/research/readings?asset=BTC")).json()["items"] == [receipt]
    assert not (await client.get("/api/v1/research/readings?asset=ETH")).json()["items"]
    assert not (await client.get("/api/v1/research/readings?asset=BTC&product=SWAP")).json()[
        "items"
    ]
    wrong_cursor = await client.get(
        f"/api/v1/research/readings?asset=ETH&cursor={receipt['reading_id']}"
    )
    assert wrong_cursor.status_code == 422
    for path in (
        "/api/v1/research/readings",
        "/api/v1/research/readings/{reading_id}",
        "/api/v1/research/reading-rules",
    ):
        assert path in app.openapi()["paths"]
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="other", tenant_id="foreign", username="other", roles=["viewer"], is_active=True
    )
    assert (
        await client.get(f"/api/v1/research/readings/{receipt['reading_id']}")
    ).status_code == 404
    assert not (await client.get("/api/v1/research/readings?asset=BTC")).json()["items"]
    assert (await client.post("/api/v1/research/readings", json=body)).status_code == 403


async def test_reading_invalid_json_and_rule_mismatch_return_explicit_errors(api):
    client, workbench, _ = api
    body = (await capture_request(workbench.publications)).model_dump(mode="json")
    body["rule_digest"] = "0" * 64
    response = await client.post("/api/v1/research/readings", json=body)
    assert (
        response.status_code == 422
        and response.json()["detail"] == "research_reading_rules_changed_refresh_page"
    )
    body["inputs"]["float"] = 1.5
    assert (await client.post("/api/v1/research/readings", json=body)).status_code == 422
