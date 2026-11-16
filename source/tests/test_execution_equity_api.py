"""Formal routes, exact OpenAPI values, no-store errors and frozen report replay."""

from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from pydantic import ValidationError
from test_execution_equity_reader import seed
from test_execution_equity_reports import basis_journal as basis_journal
from test_execution_equity_reports import input_journal as input_journal
from test_execution_equity_reports import journal as journal_fixture

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import execution_equity as endpoint
from app.main import create_app
from app.schemas.execution_equity_api import EquityExactValue

journal = journal_fixture
PATH = "/api/v1/execution/equity"
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def api(journal, monkeypatch):
    manager, _, clock, _ = journal
    _, selection, _, _ = await seed(journal)
    monkeypatch.setattr(endpoint, "db_manager", manager)
    monkeypatch.setattr(endpoint, "clock", lambda: clock[0])
    app = create_app(enable_lifespan=False)
    users = [
        CurrentUser(
            user_id="actor", tenant_id="t", username="synthetic", roles=["analyst"], is_active=True
        )
    ]
    app.dependency_overrides[get_current_user] = lambda: users[0]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://owned"
    ) as client:
        yield client, selection.model_dump(mode="json"), users, app


async def test_formal_preview_publish_get_receipt_replay_and_openapi(api):
    client, selection, _, app = api
    preview = await client.post(PATH + "/preview", json=selection)
    assert preview.status_code == 200 and preview.headers["cache-control"] == "no-store"
    result = preview.json()["result"]
    assert result["equity"] == dict(numerator="1500", denominator="1", decimal="1500")
    assert result["period_pnl"]["decimal"] == "0"
    assert result["fees"] is result["realized_pnl"] is None
    command = dict(request_id=str(uuid4()), client_report_id="monthly", selection=selection)
    receipt = await client.post(PATH + "/reports", json=command)
    assert receipt.status_code == 201
    report_id = receipt.json()["report_id"]
    report = await client.get(PATH + "/reports/" + report_id)
    assert report.status_code == 200 and report.json()["result"] == result
    assert "capture_payload" not in report.json()
    retry = await client.post(PATH + "/reports", json=command)
    assert retry.status_code == 201 and retry.json() == receipt.json()
    duplicate = await client.post(PATH + "/reports", json={**command, "request_id": str(uuid4())})
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "duplicate"
    original = await client.get(PATH + "/reports/import-receipts/" + command["request_id"])
    assert original.json() == receipt.json()
    replay = await client.post(PATH + "/reports/" + report_id + "/replay")
    assert replay.status_code == 200 and replay.json()["reproduced"]
    assert replay.json()["result"] == result and replay.headers["cache-control"] == "no-store"
    document = app.openapi()
    for suffix in (
        "/preview",
        "/reports",
        "/reports/{report_id}",
        "/reports/{report_id}/replay",
        "/reports/import-receipts/{request_id}",
    ):
        assert PATH + suffix in document["paths"]
    assert (
        document["components"]["schemas"]["EquityExactValue"]["properties"]["numerator"]["type"]
        == "string"
    )


@pytest.mark.parametrize("role", ["admin", "trader", "analyst", "viewer", "none"])
async def test_preview_is_read_only_and_publication_requires_write_role(api, role):
    client, selection, users, _ = api
    users[0] = replace(users[0], roles=[] if role == "none" else [role])
    response = await client.post(PATH + "/preview", json=selection)
    assert response.status_code == (403 if role == "none" else 200)
    assert response.headers["cache-control"] == "no-store"
    response = await client.post(
        PATH + "/reports",
        json=dict(request_id=str(uuid4()), client_report_id="one", selection=selection),
    )
    assert response.status_code == (403 if role in {"none", "viewer"} else 201)
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "field", ["equity", "period_pnl", "cash_events", "recorded_by", "verified"]
)
async def test_public_requests_cannot_upload_result_cash_prefix_or_authority(api, field):
    client, selection, _, _ = api
    response = await client.post(PATH + "/preview", json={**selection, field: "forged"})
    assert response.status_code == 422 and response.headers["cache-control"] == "no-store"


async def test_cross_tenant_missing_and_bad_json_fail_with_no_store(api):
    client, selection, users, _ = api
    missing = await client.get(PATH + "/reports/missing")
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store"
    invalid = await client.post(
        PATH + "/preview", content="{", headers={"Content-Type": "application/json"}
    )
    assert invalid.status_code == 422 and invalid.headers["cache-control"] == "no-store"
    users[0] = replace(users[0], tenant_id="other", user_id="other")
    foreign = await client.post(PATH + "/preview", json=selection)
    assert foreign.status_code == 404 and foreign.headers["cache-control"] == "no-store"


async def test_output_values_do_not_round_large_integers_and_reject_forged_ratios():
    value = EquityExactValue(numerator=10**30, denominator=1, decimal=str(10**30))
    assert value.model_dump(mode="json")["numerator"] == str(10**30)
    for numerator, denominator, decimal in (
        (True, "1", "1"),
        (0.1, "1", "0.1"),
        ("1", "0", "1"),
        ("2", "2", "1"),
        ("1", "2", "1"),
    ):
        with pytest.raises(ValidationError):
            EquityExactValue(numerator=numerator, denominator=denominator, decimal=decimal)
