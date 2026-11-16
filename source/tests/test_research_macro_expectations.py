"""Independent source, decimal, provenance, known-time and atomic append tests."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_archive_lock import ResearchArchiveError
from app.schemas.research_macro_expectations import MacroExpectationImport
from app.services.research_archive_inventory import inventory_archive
from app.services.research_macro_expectations import MacroExpectationService

NOW = datetime(2026, 10, 22, tzinfo=UTC)


def expectation_packet(*, value="0.2", release="cpi"):
    label = "Core CPI m/m" if release == "cpi" else "Core PPI m/m"
    return dict(
        provider="investing_calendar",
        release=release,
        reference_month="2026-09",
        scheduled_at=f"2026-10-{'14' if release == 'cpi' else '15'}T12:30:00Z",
        observed_at=(NOW - timedelta(minutes=1)).isoformat(),
        source_url="https://www.investing.com/news/economy-news/test-fixture-preview-1234567",
        source_published_on="2026-10-12",
        source_snapshot_at="2026-10-12T17:10:00Z",
        period_basis="linked_official_release",
        release_source_url=f"https://www.bls.gov/news.release/archives/{release}_"
        + ("10142026.htm" if release == "cpi" else "10152026.htm"),
        source_text=f"TEST FIXTURE September inflation forecast. {label} forecast {value}%.",
        measures=[
            dict(
                metric=f"us_core_{release}_mom",
                source_label=label,
                series="less_food_energy" if release == "cpi" else "final_demand_less_food_energy",
                change="mom",
                adjustment="SA",
                value=value,
                source_excerpt=f"{label} forecast {value}%.",
                locator="Fixture forecast column",
            )
        ],
    )


def test_provider_preview_preserves_case_sensitive_article_identifier():
    packet = expectation_packet()
    packet["source_url"] = (
        "https://ng.investing.com/news/stock-market-news/us-inflation-data-preview-september-cpi-and-what-it-means-for-markets-93CH-2732369"
    )
    assert MacroExpectationImport.model_validate(packet).source_url == packet["source_url"]


@pytest.mark.parametrize(
    "defect",
    [
        "float",
        "bool",
        "nan",
        "wrong_series",
        "adjustment",
        "unit",
        "label",
        "provider",
        "host",
        "query",
        "credentials",
        "port",
        "fragment",
        "scheme",
        "naive",
        "future_source",
        "ambiguous_publication",
        "wrong_official_day",
        "wrong_kind",
        "duplicate",
        "missing_excerpt",
        "wrong_value",
        "source_period",
        "personal_forecast",
        "raw_http_claim",
    ],
)
def test_invalid_or_ambiguous_forecast_cannot_be_imported(defect):
    value = expectation_packet()
    measure = value["measures"][0]
    if defect in {"float", "bool", "nan"}:
        measure["value"] = {"float": 0.2, "bool": False, "nan": "NaN"}[defect]
    elif defect == "wrong_series":
        measure["series"] = "all_items"
    elif defect == "adjustment":
        measure["adjustment"] = "NSA"
    elif defect == "unit":
        measure["unit"] = "USD"
    elif defect == "label":
        measure["source_label"] = "Personal expectation"
    elif defect == "provider":
        value["provider"] = "personal"
    elif defect == "host":
        value["source_url"] = value["source_url"].replace(
            "www.investing.com", "www.investing.com.example.org"
        )
    elif defect == "query":
        value["source_url"] += "?token=secret"
    elif defect == "credentials":
        value["source_url"] = value["source_url"].replace("https://", "https://name:pass@")
    elif defect == "port":
        value["source_url"] = value["source_url"].replace(".com/", ".com:443/")
    elif defect == "fragment":
        value["source_url"] += "#source"
    elif defect == "scheme":
        value["source_url"] = value["source_url"].replace("https:", "http:")
    elif defect == "naive":
        value["observed_at"] = "2026-10-22T00:00:00"
    elif defect == "future_source":
        value["source_snapshot_at"] = "2026-10-23T00:00:00Z"
    elif defect == "ambiguous_publication":
        value["source_published_at"] = "2026-10-12T17:10:00Z"
    elif defect == "wrong_official_day":
        value["release_source_url"] = value["release_source_url"].replace("1014", "1015")
    elif defect == "wrong_kind":
        value["release"] = "ppi"
    elif defect == "duplicate":
        value["measures"] *= 2
    elif defect == "missing_excerpt":
        value["source_text"] = "TEST FIXTURE September forecast document does not include the row."
    elif defect == "wrong_value":
        measure["value"] = "0.3"
    elif defect == "source_period":
        value["period_basis"] = "explicit_source_period"
    elif defect == "personal_forecast":
        value["survey_method"] = "publisher_reports_economist_survey"
    else:
        value["evidence_kind"] = "raw_http"
    with pytest.raises(ValueError):
        MacroExpectationImport.model_validate(value)


async def test_forecast_is_immutable_first_known_and_archived(publisher, tmp_path):
    at = {"now": NOW}
    service = MacroExpectationService(
        publisher.database, publisher.documents, clock=lambda: at["now"]
    )
    packet = expectation_packet(value="0")
    saved = await service.publish(packet)
    assert saved.forecast.measures[0].value == 0
    assert saved.recorded_at == NOW
    assert await service.read(saved.forecast_id, as_of=NOW - timedelta(microseconds=1)) is None
    assert not (await service.page("cpi", as_of=NOW - timedelta(microseconds=1))).records
    at["now"] += timedelta(days=1)
    packet["observed_at"] = at["now"].isoformat()
    assert await service.publish(packet) == saved
    assert await service.read(saved.forecast_id) == saved
    assert (await service.page("cpi", month="2026-09")).records == (saved,)
    assert not (await service.page("ppi")).records
    audit = inventory_archive(tmp_path / "publication.db", publisher.documents.root)
    assert not audit.issues and audit.unique_referenced_objects == 2
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 1
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_revised_provider_snapshot_appends_without_rewriting(publisher):
    at = {"now": NOW}
    service = MacroExpectationService(
        publisher.database, publisher.documents, clock=lambda: at["now"]
    )
    first = await service.publish(expectation_packet())
    at["now"] += timedelta(minutes=1)
    second = await service.publish(expectation_packet(value="0.3"))
    assert first.forecast_id != second.forecast_id
    assert await service.read(first.forecast_id) == first
    assert (await service.page("cpi")).records == (second, first)


async def test_archive_failure_does_not_publish_or_erase_old_forecast(publisher, monkeypatch):
    service = MacroExpectationService(publisher.database, publisher.documents, clock=lambda: NOW)
    original = await service.publish(expectation_packet())

    def fail(raw):
        raise ResearchArchiveError("research_archive_quota_exceeded")

    monkeypatch.setattr(publisher.documents, "put", fail)
    with pytest.raises(ResearchArchiveError):
        await service.publish(expectation_packet(value="0.4"))
    assert (await service.page("cpi")).records == (original,)


async def test_corrupt_row_cannot_be_promoted_to_provider_consensus(publisher):
    service = MacroExpectationService(publisher.database, publisher.documents, clock=lambda: NOW)
    original = await service.publish(expectation_packet())
    async with publisher.database.writer_session() as session:
        row = await session.get(EventStore, original.forecast_id)
        payload = deepcopy(row.payload)
        payload["measures"][0]["value"] = "9"
        row.payload = payload  # Explicit corruption fixture, never an application update path.
    with pytest.raises(ValueError):
        await service.read(original.forecast_id)
    page = await service.page("cpi")
    assert page.unreadable_records == 1 and not page.records
