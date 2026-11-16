"""Curated CPI/PPI: provenance, availability, revisions and atomicity."""

import asyncio
import copy
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories import research_macro_import as repository
from app.repositories.research_archive_lock import ResearchArchiveError
from app.schemas.research_macro_import import SPECS, MacroReleaseImport
from app.services.research_archive_inventory import inventory_archive
from app.services.research_macro_import import MacroReleaseImportService

NOW = datetime(2026, 10, 20, 3, tzinfo=UTC)


def packet(release="cpi", *, value="0.3"):
    return {
        "release": release,
        "reference_month": "2026-09",
        "published_at": f"2026-10-{'14' if release == 'cpi' else '15'}T12:30:00Z",
        "observed_at": "2026-10-20T02:59:00Z",
        "source_url": f"https://www.bls.gov/news.release/archives/{release}_"
        + ("10142026.htm" if release == "cpi" else "10152026.htm"),
        "source_text": f"TEST FIXTURE September 2026. All items monthly: {value} percent.",
        "measures": [
            {
                "metric": f"us_{release}_mom",
                "series": "all_items" if release == "cpi" else "final_demand",
                "change": "mom",
                "adjustment": "SA",
                "value": value,
                "source_excerpt": f"All items monthly: {value} percent.",
                "locator": "Synthetic fixture first paragraph",
                "provisional": release == "ppi",
            }
        ],
    }


@pytest.fixture
def importer(publisher):
    state = {"at": NOW}
    return (
        MacroReleaseImportService(
            publisher.database, publisher.documents, clock=lambda: state["at"]
        ),
        state,
    )


@pytest.mark.parametrize("metric,spec", SPECS.items())
def test_exact_supported_definitions_and_explicit_adjustment(metric, spec):
    value = packet(spec[0])
    value["measures"][0].update(metric=metric, series=spec[1], change=spec[2], adjustment=spec[3])
    parsed = MacroReleaseImport.model_validate(value)
    assert parsed.measures[0].value == Decimal("0.3")


@pytest.mark.parametrize(
    "defect",
    [
        "float",
        "bool",
        "nan",
        "wrong_unit",
        "wrong_series",
        "wrong_adjustment",
        "metric",
        "wrong_kind",
        "duplicate",
        "excerpt",
        "number",
        "month",
        "period_label",
        "future_period",
        "naive",
        "published_after_observed",
        "url_host",
        "url_query",
        "url_date",
        "raw_http_claim",
        "first_print_claim",
        "empty_measures",
    ],
)
def test_bad_or_ambiguous_packet_is_rejected(defect):
    data = packet()
    measure = data["measures"][0]
    if defect in {"float", "bool", "nan"}:
        measure["value"] = {"float": 0.3, "bool": True, "nan": "NaN"}[defect]
    elif defect == "wrong_unit":
        measure["unit"] = "percent"
    elif defect == "wrong_series":
        measure["series"] = "food"
    elif defect == "wrong_adjustment":
        measure["adjustment"] = "NSA"
    elif defect == "metric":
        measure["metric"] = "us_cpi_index"
    elif defect == "wrong_kind":
        data["release"] = "ppi"
        data["source_url"] = data["source_url"].replace("cpi_", "ppi_")
    elif defect == "duplicate":
        data["measures"].append(copy.deepcopy(measure))
    elif defect == "excerpt":
        data["source_text"] = "September 2026; unrelated excerpt with different values."
    elif defect == "number":
        measure["value"] = "0.4"
    elif defect == "month":
        data["reference_month"] = "2026-13"
    elif defect == "period_label":
        data["reference_month"] = "2026-08"
    elif defect == "future_period":
        data["reference_month"] = "2026-10"
    elif defect == "naive":
        data["observed_at"] = "2026-10-20T02:59:00"
    elif defect == "published_after_observed":
        data["observed_at"] = "2026-10-13T12:30:00Z"
    elif defect == "url_host":
        data["source_url"] = data["source_url"].replace("www.bls.gov", "www.bls.gov.example.com")
    elif defect == "url_query":
        data["source_url"] += "?token=secret"
    elif defect == "url_date":
        data["source_url"] = data["source_url"].replace("1014", "1015")
    elif defect == "raw_http_claim":
        data["evidence_kind"] = "raw_http"
    elif defect == "first_print_claim":
        data["report_version"] = "first_release"
    elif defect == "empty_measures":
        data["measures"] = []
    with pytest.raises(ValueError):
        MacroReleaseImport.model_validate(data)


async def test_publish_replay_archive_protection_and_no_backdated_knowledge(
    importer, publisher, tmp_path
):
    service, _ = importer
    result = await service.publish(packet())
    fact = result.facts[0]
    assert fact.fact.available_at == fact.recorded_at == NOW
    assert fact.fact.event_time == datetime(2026, 10, 14, 12, 30, tzinfo=UTC)
    assert fact.fact.quality == "manual" and fact.fact.source == "bls_curated"
    assert fact.fact.values == {"actual": Decimal("0.3")}
    assert fact.fact.metadata["evidence_kind"] == "tool_extracted_text"
    assert fact.fact.metadata["surprise_status"] == "not_evaluated"
    assert (await service.verify(result.receipt.import_id)).matched
    assert await service.read(result.receipt.import_id, as_of=NOW - timedelta(seconds=1)) is None
    assert not (await service.view("cpi", as_of=NOW - timedelta(seconds=1))).publications
    assert (await service.view("ppi")).status == "source_unavailable"
    assert (await service.view("cpi", month="2026-08")).status == "source_unavailable"
    audit = inventory_archive(tmp_path / "publication.db", publisher.documents.root)
    assert not audit.issues and audit.unique_referenced_objects == 2
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 2


async def test_repeat_reobservation_and_concurrent_retries_preserve_first_known(
    importer, publisher
):
    service, state = importer
    original = await service.publish(packet())
    state["at"] += timedelta(hours=1)
    again = packet()
    again["observed_at"] = state["at"].isoformat()
    results = await asyncio.gather(*(service.publish(again) for _ in range(8)))
    assert results == [original] * 8
    assert original.facts[0].fact.available_at == NOW
    # A-B-A does not destroy either immutable report version.
    second = await service.publish(packet(value="0.4"))
    assert second.receipt.import_id != original.receipt.import_id
    assert await service.publish(packet()) == original
    view = await service.view("cpi", month="2026-09")
    assert view.publications == (second, original)
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 4


async def test_simultaneous_first_imports_only_publish_one_receipt(importer, publisher):
    service, _ = importer
    results = await asyncio.gather(*(service.publish(packet()) for _ in range(4)))
    assert all(result == results[0] for result in results)
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 2


async def test_atomic_failure_rolls_back_all_measures_and_receipt(importer, publisher, monkeypatch):
    service, _ = importer
    value = packet()
    value["measures"].append(
        {**value["measures"][0], "metric": "us_core_cpi_mom", "series": "less_food_energy"}
    )
    original = repository.append_receipt

    async def fail(session, receipt):
        await original(session, receipt)
        raise RuntimeError("injected pre-commit failure")

    monkeypatch.setattr(repository, "append_receipt", fail)
    with pytest.raises(RuntimeError, match="injected"):
        await service.publish(value)
    async with publisher.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 0
    monkeypatch.setattr(repository, "append_receipt", original)
    assert len((await service.publish(value)).facts) == 2


async def test_quota_failure_leaves_previous_release_usable(importer, publisher):
    service, _ = importer
    original = await service.publish(packet())
    publisher.documents.max_storage_bytes = 0
    with pytest.raises(ResearchArchiveError):
        await service.publish(packet(value="0.4"))
    assert (await service.view("cpi")).publications == (original,)


@pytest.mark.parametrize("defect", ["document", "receipt", "fact", "event_type", "fact_time"])
async def test_bad_newest_import_does_not_erase_older_verifiable_release(
    importer, publisher, defect
):
    service, state = importer
    original = await service.publish(packet())
    state["at"] += timedelta(seconds=1)
    latest = await service.publish(packet(value="0.4"))
    if defect == "document":
        publisher.documents._path(latest.receipt.input_document).write_bytes(b"corrupt fixture")
    else:
        async with publisher.database.writer_session() as session:
            identity = latest.receipt.import_id if defect == "receipt" else latest.facts[0].fact_id
            row = await session.get(EventStore, identity)
            if defect == "receipt":
                row.payload = {**row.payload, "reference_month": "2026-08"}
            elif defect == "fact":
                row.payload = {**row.payload, "values": {"actual": "0.9"}}
            elif defect == "event_type":
                row.event_type = "wrong.fixture.v1"
            elif defect == "fact_time":
                row.ts_event = NOW
    view = await service.view("cpi")
    assert view.status == "stale" and view.publications == (original,)
    assert view.error_code == "macro_release_archive_invalid"
    with pytest.raises(ValueError):
        await service.verify(latest.receipt.import_id)


async def test_future_input_cutoff_and_unvalidated_model_copy_rejected(importer):
    service, _ = importer
    future = packet()
    future["observed_at"] = (NOW + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError, match="future"):
        await service.publish(future)
    broken = MacroReleaseImport.model_validate(packet()).model_copy(update={"release": "invented"})
    with pytest.raises(ValueError):
        await service.publish(broken)
    for cutoff in [NOW.replace(tzinfo=None), NOW + timedelta(seconds=1)]:
        with pytest.raises(ValueError):
            await service.view("cpi", as_of=cutoff)
    with pytest.raises(ValueError):
        await service.view("invented")


async def test_month_filter_precedes_limit_and_each_release_remains_independent(importer):
    service, state = importer
    first = await service.publish(packet())
    for i in range(10):
        state["at"] += timedelta(seconds=1)
        data = packet(value=f"0.{i}")
        data["source_text"] = data["source_text"].replace("September", "August")
        data["reference_month"] = "2026-08"
        await service.publish(data)
    assert len((await service.view("cpi")).publications) == 8
    assert (await service.view("cpi", month="2026-09")).publications == (first,)
    assert (await service.publish(packet("ppi"))).facts[0].fact.metric == "us_ppi_mom"
    assert len((await service.view("ppi")).publications) == 1
