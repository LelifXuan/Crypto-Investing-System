"""Public read-only composition plus separately authorized forecast imports."""

from datetime import timedelta

import pytest
from test_research_macro_analysis import NOW, add_actual, add_prices
from test_research_macro_expectations import expectation_packet
from test_research_publication import publisher as publisher
from test_research_temporal import counts
from test_research_workbench_api import api as api

from app.api.dependencies import CurrentUser, get_current_user
from app.api.v1.endpoints import research_macro
from app.db.models.eventing import EventStore
from app.services.research_macro_analysis import ResearchMacroAnalysisService
from app.services.research_macro_expectations import MacroExpectationService


@pytest.fixture
def fixed_services(publisher, monkeypatch):
    expectations = MacroExpectationService(
        publisher.database, publisher.documents, clock=lambda: NOW
    )
    analysis = ResearchMacroAnalysisService(publisher, clock=lambda: NOW)
    monkeypatch.setattr(
        research_macro, "MacroExpectationService", lambda *args, **kwargs: expectations
    )
    monkeypatch.setattr(
        research_macro, "ResearchMacroAnalysisService", lambda *args, **kwargs: analysis
    )
    return expectations, analysis


async def test_expectation_import_read_verify_and_analysis_use_typed_openapi(
    api, publisher, fixed_services
):
    client, workbench, app = api
    await add_actual(publisher)
    four, _ = await add_prices(publisher)
    response = await client.post(
        "/api/v1/research/macro-expectations/import", json=expectation_packet()
    )
    assert response.status_code == 200, response.text
    forecast = response.json()
    assert (
        await client.post("/api/v1/research/macro-expectations/import", json=expectation_packet())
    ).json() == forecast
    identity = forecast["forecast_id"]
    listing = await client.get("/api/v1/research/macro-expectations?release=cpi")
    assert listing.status_code == 200 and listing.json()["records"] == [forecast]
    checked = await client.post(f"/api/v1/research/macro-expectations/{identity}/verify")
    assert (
        checked.status_code == 200
        and checked.json()["matched"]
        and checked.json()["network_used"] is False
    )
    before = await counts(publisher)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="viewer",
        tenant_id="local",
        username="viewer",
        roles=["viewer"],
        is_active=True,
    )
    result = await client.get(
        "/api/v1/research/macro-release-context/BTC",
        params={
            "product": "SPOT",
            "as_of": NOW.isoformat(),
            "four_hour_snapshot_id": four.snapshot_id,
            "previous_as_of": (NOW - timedelta(microseconds=1)).isoformat(),
        },
    )
    assert result.status_code == 200, result.text
    value = result.json()
    assert (
        value["change_kind"] == "coverage_changed"
        and value["current"]["events"][0]["classification"] == "above_selected_forecasts"
    )
    pair = next(p for p in value["current"]["events"][0]["comparisons"] if p["status"] == "paired")
    assert pair["difference_pp"] == "0.1" and pair["forecast_id"] == identity
    assert await counts(publisher) == before and not workbench.jobs._tasks
    assert (
        await client.post("/api/v1/research/macro-expectations/import", json=expectation_packet())
    ).status_code == 403
    assert (await client.get("/api/v1/research/macro-expectations?release=cpi")).status_code == 200
    assert (
        await client.post(f"/api/v1/research/macro-expectations/{identity}/verify")
    ).status_code == 200
    paths = app.openapi()["paths"]
    for path in (
        "/api/v1/research/macro-expectations",
        "/api/v1/research/macro-release-context/{asset}",
    ):
        assert paths[path]["get"]["responses"]["200"]["content"]["application/json"]["schema"][
            "$ref"
        ]
    assert paths["/api/v1/research/macro-expectations/import"]["post"]["requestBody"]
    assert paths["/api/v1/research/macro-expectations/{forecast_id}/verify"]["post"]["responses"][
        "200"
    ]


@pytest.mark.parametrize(
    "query,status",
    [
        ({"product": "FUTURES"}, 422),
        ({"as_of": NOW.replace(tzinfo=None).isoformat()}, 422),
        ({"as_of": (NOW + timedelta(seconds=1)).isoformat()}, 422),
        ({"four_hour_snapshot_id": "unknown"}, 404),
        ({"previous_day_snapshot_id": "unknown"}, 422),
    ],
)
async def test_analysis_rejects_unknown_identity_scope_or_clock(api, fixed_services, query, status):
    client, _, _ = api
    response = await client.get(
        "/api/v1/research/macro-release-context/BTC",
        params={"product": "SPOT", "as_of": NOW.isoformat(), **query},
    )
    assert response.status_code == status


async def test_invalid_forecast_and_corrupt_archive_have_explicit_errors(
    api, publisher, fixed_services
):
    client, _, _ = api
    packet = expectation_packet()
    invalid = {**packet, "source_url": "https://untrusted.example/"}
    assert (
        await client.post("/api/v1/research/macro-expectations/import", json=invalid)
    ).status_code == 422
    for query in (
        {"release": "nfp"},
        {"release": "cpi", "reference_month": "2026-13"},
        {"release": "cpi", "as_of": (NOW + timedelta(seconds=1)).isoformat()},
    ):
        assert (
            await client.get("/api/v1/research/macro-expectations", params=query)
        ).status_code == 422
    assert (
        await client.post("/api/v1/research/macro-expectations/unknown/verify")
    ).status_code == 404
    saved = (await client.post("/api/v1/research/macro-expectations/import", json=packet)).json()
    publisher.documents._path(saved["forecast"]["source_document_sha256"]).write_bytes(
        b"broken test fixture"
    )
    assert (
        await client.post(f"/api/v1/research/macro-expectations/{saved['forecast_id']}/verify")
    ).status_code == 503
    view = (await client.get("/api/v1/research/macro-expectations?release=cpi")).json()
    assert not view["records"] and view["unreadable_records"] == 1
    result = await client.get(
        "/api/v1/research/macro-release-context/BTC",
        params={"product": "SPOT", "as_of": NOW.isoformat()},
    )
    assert result.status_code == 200
    assert result.json()["current"]["source_errors"] == ["cpi_forecast_archive_unavailable"]


async def test_corrupt_price_metadata_is_partial_200_not_whole_macro_422(
    api, publisher, fixed_services
):
    client, _, _ = api
    await add_actual(publisher)
    four, _ = await add_prices(publisher)
    day, _ = await add_prices(publisher, timeframe="1d")
    async with publisher.database.writer_session() as session:
        row = await session.get(EventStore, four.snapshot_id)
        row.payload = {
            **row.payload,
            "analysis": {**row.payload["analysis"], "close": "corrupt fixture"},
        }
    response = await client.get(
        "/api/v1/research/macro-release-context/BTC",
        params={
            "product": "SPOT",
            "as_of": NOW.isoformat(),
            "four_hour_snapshot_id": four.snapshot_id,
            "day_snapshot_id": day.snapshot_id,
        },
    )
    assert response.status_code == 200, response.text
    current = response.json()["current"]
    assert current["source_errors"] == ["price_4h_publication_unavailable"]
    assert current["events"][0]["actual_head"]["status"] == "ready"
    assert [r["status"] for r in current["events"][0]["reactions"]] == [
        "source_unavailable",
        "observed",
    ]
