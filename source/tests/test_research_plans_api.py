from test_research_plans import publish, write_request
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user


async def test_plan_rest_full_cycle_openapi_roles_and_tenant_isolation(api):
    client, workbench, app = api
    day, _ = await publish(workbench.publications, timeframe="1d")
    four, _ = await publish(workbench.publications)
    request = write_request([day.snapshot_id, four.snapshot_id]).model_dump(mode="json")
    first = await client.post("/api/v1/research/plans", json=request)
    assert first.status_code == 201, first.text
    revision = first.json()
    assert revision["execution_authority"] == "none"
    assert revision["request"]["terms"]["initial_capital"] == "100.123456789012345678"
    assert (await client.post("/api/v1/research/plans", json=request)).json() == revision
    listing = await client.get("/api/v1/research/plans?asset=BTC")
    assert listing.json()["items"] == [revision]
    history = await client.get(f"/api/v1/research/plans/{revision['plan_id']}/revisions")
    assert history.json() == [revision]
    # Automatic publication selection is known-at-cutoff, never an external fetch.
    review = await client.post(
        f"/api/v1/research/plan-revisions/{revision['revision_id']}/replay", json={}
    )
    assert review.status_code == 200, review.text
    assert review.json()["state"] == "awaiting_trigger"
    assert review.json()["data_status"] == "no_complete_bar"
    assert review.json()["evaluation_snapshot_id"] == four.snapshot_id
    assert "/api/v1/research/plans" in app.openapi()["paths"]
    schema = app.openapi()
    input_ref = schema["paths"]["/api/v1/research/plans"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["$ref"]
    assert input_ref.rsplit("/", 1)[-1].startswith("ResearchPlanWrite")
    assert "terms" in schema["components"]["schemas"][input_ref.rsplit("/", 1)[-1]]["required"]
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="other", tenant_id="foreign", username="x", roles=["viewer"], is_active=True
    )
    assert not (await client.get("/api/v1/research/plans?asset=BTC")).json()["items"]
    assert (
        await client.get(f"/api/v1/research/plan-revisions/{revision['revision_id']}")
    ).status_code == 404
    assert (await client.post("/api/v1/research/plans", json=request)).status_code == 403


async def test_plan_reference_rest_receipt_openapi_and_tamper_rejection(api):
    from uuid import uuid4

    from test_research_technical import swing_bars

    from app.services.research_chart import build_research_chart

    client, workbench, app = api
    day, _ = await publish(workbench.publications, timeframe="1d")
    four, source = await publish(workbench.publications, bars=swing_bars())
    fib = build_research_chart(four, source, 20).technical.fibonacci
    request = write_request([day.snapshot_id, four.snapshot_id]).model_dump(mode="json")
    level = next(v for v in fib.levels if v.kind == "retracement" and str(v.ratio) == "0.5")
    request["terms"]["trigger"]["price"] = str(level.price)
    reference = dict(
        target="trigger",
        snapshot_id=four.snapshot_id,
        selection="automatic",
        anchor_keys=[a.key for a in fib.anchors],
        kind="retracement",
        ratio="0.5",
    )
    request["evidence"]["level_references"] = [reference]
    created = await client.post("/api/v1/research/plans", json=request)
    assert created.status_code == 201, created.text
    revision = created.json()
    assert revision["frozen"]["level_references"][0]["price"] == str(level.price)
    assert revision["frozen"]["level_references"][0]["anchors"][0]["key"] == fib.anchors[0].key
    assert (
        await client.get(f"/api/v1/research/plan-revisions/{revision['revision_id']}")
    ).json() == revision
    assert (await client.post("/api/v1/research/plans", json=request)).json() == revision
    request["request_id"] = str(uuid4())
    request["terms"]["trigger"]["price"] = "116"
    invalid = await client.post("/api/v1/research/plans", json=request)
    assert (
        invalid.status_code == 422
        and invalid.json()["detail"] == "research_plan_reference_price_mismatch"
    )
    spec = app.openapi()
    schema = spec["components"]["schemas"]
    input_name = spec["paths"]["/api/v1/research/plans"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["$ref"].rsplit("/", 1)[-1]
    evidence_name = schema[input_name]["properties"]["evidence"]["$ref"].rsplit("/", 1)[-1]
    assert schema[evidence_name]["properties"]["level_references"]["maxItems"] == 2
    assert any(name.startswith("FrozenPlanLevelReference") for name in schema)
