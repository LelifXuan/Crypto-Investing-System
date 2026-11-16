"""Per-metric immutable heads never borrow another reference month."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

from test_research_macro_import import packet
from test_research_publication import publisher as publisher
from test_research_temporal import counts

from app.schemas.research_macro_import import SPECS
from app.services.research_macro_import import MacroReleaseImportService
from app.services.research_macro_release_heads import known_release_head

NOW = datetime(2026, 10, 22, tzinfo=UTC)


def complete_packet(release="cpi", value="0.3"):
    result = packet(release, value=value)
    sample = result["measures"][0]
    result["measures"] = [
        dict(sample, metric=metric, series=spec[1], change=spec[2], adjustment=spec[3])
        for metric, spec in SPECS.items()
        if spec[0] == release
    ]
    return result


async def head(publisher, release="cpi", cutoff=NOW):
    return await known_release_head(publisher.database, publisher.documents, release, cutoff)


async def test_current_head_is_read_only_exact_and_not_available_before_import(publisher):
    service = MacroReleaseImportService(publisher.database, publisher.documents, clock=lambda: NOW)
    saved = await service.publish(complete_packet())
    before = await counts(publisher)
    result = await head(publisher)
    assert result.status == "ready" and result.reference_month == "2026-09"
    assert result.event_time == datetime(2026, 10, 14, 12, 30, tzinfo=UTC)
    assert {m.import_id for m in result.measures} == {saved.receipt.import_id}
    assert all(str(m.record.fact.values["actual"]) == "0.3" for m in result.measures)
    assert (
        await head(publisher, cutoff=NOW - timedelta(microseconds=1))
    ).status == "source_unavailable"
    assert (await head(publisher, "ppi")).status == "source_unavailable"
    assert await counts(publisher) == before


async def test_partial_revisions_preserve_other_metrics_of_same_month(publisher):
    state = {"at": NOW - timedelta(minutes=1)}
    service = MacroReleaseImportService(
        publisher.database, publisher.documents, clock=lambda: state["at"]
    )
    first = await service.publish(complete_packet())
    state["at"] = NOW
    second = await service.publish(packet(value="0.4"))
    result = await head(publisher)
    assert result.status == "ready" and len(result.measures) == 4
    assert (
        next(m for m in result.measures if m.record.fact.metric == "us_cpi_mom").import_id
        == second.receipt.import_id
    )
    assert {m.import_id for m in result.measures if m.record.fact.metric != "us_cpi_mom"} == {
        first.receipt.import_id
    }


async def test_new_partial_month_never_filled_with_previous_month(publisher):
    state = {"at": NOW - timedelta(minutes=1)}
    service = MacroReleaseImportService(
        publisher.database, publisher.documents, clock=lambda: state["at"]
    )
    old = complete_packet()
    old.update(
        reference_month="2026-08",
        published_at="2026-09-11T12:30:00Z",
        source_url="https://www.bls.gov/news.release/archives/cpi_09112026.htm",
        source_text=old["source_text"].replace("September 2026", "August 2026"),
    )
    await service.publish(old)
    state["at"] = NOW
    await service.publish(packet())
    result = await head(publisher)
    assert result.status == "partial" and result.reference_month == "2026-09"
    assert len(result.measures) == 1 and not result.issues


async def test_delayed_old_month_import_storm_does_not_starve_newer_month(publisher):
    state = {"at": NOW - timedelta(minutes=1)}
    service = MacroReleaseImportService(
        publisher.database, publisher.documents, clock=lambda: state["at"]
    )
    await service.publish(complete_packet())
    for index in range(35):
        state["at"] += timedelta(seconds=1)
        old = packet(value=str(index))
        old.update(
            reference_month="2026-08",
            published_at="2026-09-11T12:30:00Z",
            source_url="https://www.bls.gov/news.release/archives/cpi_09112026.htm",
            source_text=old["source_text"].replace("September 2026", "August 2026"),
        )
        await service.publish(old)
    result = await head(publisher)
    assert result.status == "ready" and result.reference_month == "2026-09"


async def test_unreadable_latest_head_keeps_lkg_but_marks_stale(publisher):
    state = {"at": NOW - timedelta(minutes=1)}
    service = MacroReleaseImportService(
        publisher.database, publisher.documents, clock=lambda: state["at"]
    )
    previous = await service.publish(complete_packet())
    state["at"] = NOW
    current = await service.publish(complete_packet(value="0.4"))
    publisher.documents._path(current.receipt.input_document).write_bytes(b"corrupt TEST FIXTURE")
    result = await head(publisher)
    assert result.status == "stale" and result.issues == ("archive_unreadable",)
    assert {m.import_id for m in result.measures} == {previous.receipt.import_id}


async def test_unselected_old_corruption_does_not_poison_complete_head(publisher):
    state = {"at": NOW - timedelta(minutes=1)}
    service = MacroReleaseImportService(
        publisher.database, publisher.documents, clock=lambda: state["at"]
    )
    old = await service.publish(complete_packet())
    state["at"] = NOW
    await service.publish(complete_packet(value="0.4"))
    publisher.documents._path(old.receipt.input_document).write_bytes(b"corrupt TEST FIXTURE")
    assert (await head(publisher)).status == "ready"


async def test_disagreeing_official_release_times_not_fused_into_one_event(publisher):
    state = {"at": NOW - timedelta(minutes=1)}
    service = MacroReleaseImportService(
        publisher.database, publisher.documents, clock=lambda: state["at"]
    )
    await service.publish(complete_packet())
    state["at"] = NOW
    later = deepcopy(packet(value="0.4"))
    later["published_at"] = "2026-10-14T13:30:00Z"
    await service.publish(later)
    result = await head(publisher)
    assert result.status == "stale" and result.event_time is None
    assert "release_time_conflict" in result.issues
