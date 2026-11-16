"""Existing REST paths admit explicit v2 inputs without adding trading authority."""

from dataclasses import replace
from uuid import uuid4

import pytest
from test_execution_boundary_journal import boundary_data
from test_execution_report_api import api as api_fixture
from test_execution_report_journal import basis_journal as basis_journal
from test_execution_report_journal import counts
from test_execution_report_journal import journal as journal_fixture

from app.schemas.execution_import import canonical

api = api_fixture
journal = journal_fixture
PATH = "/api/v1/execution/report-inputs"
pytestmark = pytest.mark.asyncio


async def test_formal_rest_roundtrip_v2_original_receipt_and_openapi(api, journal):
    client, _, _, app = api
    data, _ = await boundary_data(journal)
    raw = dict(
        request_id=str(uuid4()),
        fact=data,
        evidence=dict(document_sha256="a" * 64, row_reference="api-boundary"),
    )
    # Use the validated DTO only to serialize UTC/Decimal public inputs.
    from app.schemas.execution_report_inputs import ReportInputImport

    raw = ReportInputImport.model_validate(raw).model_dump(mode="json")
    receipt = await client.post(PATH, json=raw)
    assert receipt.status_code == 201 and receipt.headers["cache-control"] == "no-store"
    fact_id = receipt.json()["fact_id"]
    record = await client.get(PATH + "/" + fact_id)
    assert record.status_code == 200
    assert record.json()["fact"]["declarations"]["version"] == "account-declarations-v2"
    assert record.json()["known_at"] == receipt.json()["accepted_at"]
    assert (await client.post(PATH, json=raw)).json() == receipt.json()
    original = await client.get(PATH + "/import-receipts/" + raw["request_id"])
    assert original.json() == receipt.json()
    schemas = app.openapi()["components"]["schemas"]
    # FastAPI separates input/output schemas when their decimal encodings differ.
    for name in ("AccountDeclarationsV2", "SettlementSelectionV2"):
        assert name in schemas or name + "-Input" in schemas
    convention = schemas.get(
        "EconomicConventionInput", schemas.get("EconomicConventionInput-Input")
    )
    assert convention["properties"]["economic_entry_method"]["enum"] == [
        "AVG_COST",
        "FIFO",
        "UNKNOWN",
    ]


async def test_reference_failure_is_422_and_has_no_created_receipt(api, journal):
    from app.schemas.execution_report_inputs import ReportInputImport

    client, manager, _, _ = api
    data, _ = await boundary_data(journal)
    data["declarations"]["economic_conventions"][0]["position_basis_fact_id"] = data[
        "declarations"
    ]["wallet_semantics"]["wallet_fact_id"]
    raw = ReportInputImport(
        request_id=uuid4(),
        fact=data,
        evidence=dict(document_sha256="a" * 64, row_reference="invalid-reference"),
    ).model_dump(mode="json")
    before = await counts(manager)
    response = await client.post(PATH, json=raw)
    assert (
        response.status_code == 422
        and response.json()["detail"] == "report_input_reference_scope_invalid"
    )
    assert response.headers["cache-control"] == "no-store"
    assert await counts(manager) == before
    assert (await client.get(PATH + "/import-receipts/" + raw["request_id"])).status_code == 404


async def test_v2_does_not_grant_viewers_write_access(api, journal):
    from app.schemas.execution_report_inputs import ReportInputImport

    client, _, users, _ = api
    data, _ = await boundary_data(journal)
    users[0] = replace(users[0], roles=["viewer"])
    raw = ReportInputImport(
        request_id=uuid4(),
        fact=data,
        evidence=dict(document_sha256="a" * 64, row_reference="read-only"),
    ).model_dump(mode="json")
    assert (await client.post(PATH, json=raw)).status_code == 403


async def test_future_wire_version_is_rejected_by_existing_endpoint(api):
    from test_execution_account_boundaries import v2_declaration

    client, _, _, _ = api
    data = v2_declaration()
    data["declarations"]["version"] = "account-declarations-v99"
    response = await client.post(
        PATH,
        json=dict(
            request_id=str(uuid4()),
            fact=canonical(data),
            evidence=dict(document_sha256="a" * 64, row_reference="unknown-version"),
        ),
    )
    assert response.status_code == 422
