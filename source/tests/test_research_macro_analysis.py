"""Actuals, independent forecasts and exact-market prices remain separate inputs."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from test_research_macro_expectations import expectation_packet
from test_research_macro_release_heads import complete_packet
from test_research_plans import bar
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish

from app.db.models.eventing import EventStore
from app.schemas.research_macro_analysis import ResearchMacroAnalysis
from app.services.research_macro_analysis import (
    MacroAnalysisError,
    ResearchMacroAnalysisService,
    frame_change,
)
from app.services.research_macro_expectations import MacroExpectationService
from app.services.research_macro_import import MacroReleaseImportService

NOW = datetime(2026, 10, 22, 1, tzinfo=UTC)
CPI = datetime(2026, 10, 14, 12, 30, tzinfo=UTC)
PPI = datetime(2026, 10, 15, 12, 30, tzinfo=UTC)


async def add_actual(publisher, release="cpi", *, at=NOW, value="0.3", month=None):
    packet = complete_packet(release, value)
    packet["observed_at"] = (at - timedelta(seconds=1)).isoformat()
    if month:
        packet["reference_month"] = month
        packet["source_text"] += " August 2026."
    return await MacroReleaseImportService(
        publisher.database, publisher.documents, clock=lambda: at
    ).publish(packet)


async def add_forecast(publisher, release="cpi", *, at=NOW, value="0.2", future=False):
    packet = expectation_packet(release=release, value=value)
    packet["observed_at"] = (at - timedelta(seconds=1)).isoformat()
    if future:
        packet.update(
            reference_month="2026-10",
            scheduled_at="2026-11-10T13:30:00Z",
            release_source_url="https://www.bls.gov/news.release/archives/cpi_11102026.htm",
        )
    return await MacroExpectationService(
        publisher.database, publisher.documents, clock=lambda: at
    ).publish(packet)


async def add_prices(publisher, *, at=NOW, product="SPOT", timeframe="4h", close=None, revise=None):
    close = close or NOW.replace(hour=0)
    duration = timedelta(hours=4) if timeframe == "4h" else timedelta(days=1)
    rows = []
    for i in range(200):
        opened = close - duration * (200 - i)
        value = (
            "110"
            if opened == CPI.replace(hour=12 if timeframe == "4h" else 0, minute=0)
            else "90"
            if opened == PPI.replace(hour=12 if timeframe == "4h" else 0, minute=0)
            else "100"
        )
        row = bar(opened, close=value, low="80")
        if revise and opened == CPI.replace(hour=12, minute=0):
            row = row.model_copy(update=revise)
        rows.append(row)
    return await publish(
        publisher, close, timeframe=timeframe, product=product, bars=tuple(rows), seen=at
    )


def request(four=None, day=None, **changes):
    value = dict(
        asset="BTC",
        product="SPOT",
        as_of=NOW,
        four_hour_snapshot_id=four.snapshot_id if four else None,
        day_snapshot_id=day.snapshot_id if day else None,
    )
    value.update(changes)
    return value


def service(publisher):
    return ResearchMacroAnalysisService(publisher, clock=lambda: NOW)


def release(frame, name="cpi", when=None):
    return next(
        e for e in frame.events if e.release == name and (when is None or e.scheduled_at == when)
    )


async def test_real_archive_composition_is_readonly_exact_compact_and_never_votes(publisher):
    for name in ("cpi", "ppi"):
        await add_actual(publisher, name)
        await add_forecast(publisher, name)
    four, _ = await add_prices(publisher)
    day, _ = await add_prices(publisher, timeframe="1d")
    before = await counts(publisher)
    result = await service(publisher).read(**request(four, day))
    assert result.change_kind == "not_compared" and len(result.current.events) == 2
    for name, change in [("cpi", "10"), ("ppi", "-10")]:
        event = release(result.current, name)
        assert event.actual_head.status == "ready"
        assert len(event.forecasts) == 1 and len(event.comparisons) == 4
        paired = next(c for c in event.comparisons if c.metric == f"us_core_{name}_mom")
        assert (
            paired.difference_pp == Decimal("0.1") and paired.pre_release_basis == "source_reported"
        )
        assert paired.system_knowledge == "after_release" and paired.status == "paired"
        assert event.classification == "above_selected_forecasts"
        assert len([c for c in event.comparisons if c.status == "actual_only"]) == 3
        reaction = event.reactions[0]
        assert reaction.series.product == "SPOT" and reaction.percent_change == Decimal(change)
        assert (reaction.before_event_gap_ms, reaction.after_event_gap_ms) == (1800000, 12600000)
        assert event.reactions[1].before_event_gap_ms == 45000000
        assert event.price_response_is == "independent_observation_not_macro_attribution"
    assert await counts(publisher) == before and before[1] == 0
    assert ResearchMacroAnalysis.model_validate_json(result.model_dump_json()) == result


async def test_empty_sources_are_unavailable_not_neutral_or_published(publisher):
    result = await service(publisher).read(**request())
    assert all(
        e.classification == "unavailable" and not e.reactions and not e.forecasts
        for e in result.current.events
    )
    assert not result.current.source_errors and not result.current.scan_limited
    assert all(
        c.status == "unavailable" and c.difference_pp is None
        for e in result.current.events
        for c in e.comparisons
    )
    assert await counts(publisher) == (0, 0)


async def test_late_one_release_import_is_coverage_even_with_another_already_known(publisher):
    previous = NOW - timedelta(minutes=1)
    await add_actual(publisher, "ppi", at=previous)
    await add_actual(publisher, at=NOW)
    await add_forecast(publisher, at=NOW)
    result = await service(publisher).read(**request(previous_as_of=previous))
    assert release(result.previous).classification == "unavailable"
    assert release(result.previous, "ppi").classification == "actual_only"
    assert result.change_kind == "coverage_changed"
    assert release(result.current).classification == "above_selected_forecasts"
    assert not release(result.previous).forecasts


async def test_same_event_actual_revision_is_not_a_new_macro_release(publisher):
    previous = NOW - timedelta(minutes=1)
    old = await add_actual(publisher, at=previous)
    new = await add_actual(publisher, at=NOW, value="0.4")
    result = await service(publisher).read(**request(previous_as_of=previous))
    assert result.change_kind == "release_input_revised"
    assert set(result.previous.release_import_ids) == {old.receipt.import_id}
    assert set(result.current.release_import_ids) == {new.receipt.import_id}


async def test_actual_release_between_cutoffs_is_new_observation_not_late_backfill(publisher):
    at = CPI + timedelta(seconds=2)
    await add_actual(publisher, at=at)
    result = await service(publisher).read(
        **request(as_of=at, previous_as_of=CPI - timedelta(seconds=1))
    )
    assert result.change_kind == "release_observation_changed"


async def test_future_forecast_has_no_actual_or_fabricated_price_response(publisher):
    await add_forecast(publisher, future=True)
    result = await service(publisher).read(**request())
    event = release(result.current)
    assert event.reference_month == "2026-10" and event.classification == "forecast_only"
    assert event.actual_head is None and not event.reactions
    assert all(c.difference_pp is None for c in event.comparisons)


async def test_next_forecast_and_latest_actual_are_separate_events(publisher):
    await add_actual(publisher)
    await add_forecast(publisher)
    await add_forecast(publisher, future=True)
    result = await service(publisher).read(**request())
    events = [e for e in result.current.events if e.release == "cpi"]
    assert [e.reference_month for e in events] == ["2026-09", "2026-10"]
    assert (
        events[0].classification == "above_selected_forecasts"
        and events[1].classification == "forecast_only"
    )
    assert not events[1].reactions


async def test_corrupt_price_or_forecast_preserves_other_independent_evidence(publisher):
    await add_actual(publisher)
    forecast = await add_forecast(publisher)
    four, _ = await add_prices(publisher)
    day, _ = await add_prices(publisher, timeframe="1d")
    publisher.documents._path(four.history_document).write_bytes(b"broken test fixture")
    publisher.documents._path(forecast.forecast.source_document_sha256).write_bytes(
        b"broken test fixture"
    )
    before = await counts(publisher)
    result = await service(publisher).read(**request(four, day))
    event = release(result.current)
    assert event.actual_head.status == "ready" and event.classification == "actual_only"
    assert [r.status for r in event.reactions] == ["source_unavailable", "observed"]
    assert set(result.current.source_errors) == {
        "cpi_forecast_archive_unavailable",
        "price_4h_archive_unavailable",
    }
    assert await counts(publisher) == before


async def test_corrupt_price_publication_only_degrades_that_period(publisher):
    await add_actual(publisher)
    await add_forecast(publisher)
    four, _ = await add_prices(publisher)
    day, _ = await add_prices(publisher, timeframe="1d")
    async with publisher.database.writer_session() as session:
        row = await session.get(EventStore, four.snapshot_id)
        value = dict(row.payload)
        value["analysis"] = {**value["analysis"], "close": "corrupt fixture"}
        row.payload = value
    before = await counts(publisher)
    result = await service(publisher).read(**request(four, day))
    event = release(result.current)
    assert event.classification == "above_selected_forecasts"
    assert [r.status for r in event.reactions] == ["source_unavailable", "observed"]
    assert result.current.source_errors == ("price_4h_publication_unavailable",)
    assert event.actual_head.status == "ready" and await counts(publisher) == before


async def test_conflicting_vintage_retains_both_witnesses_without_numeric_surprise(publisher):
    await add_actual(publisher)
    one = await add_forecast(publisher, value="0.2")
    two = await add_forecast(publisher, value="0.4")
    result = await service(publisher).read(**request())
    event = release(result.current)
    pair = next(c for c in event.comparisons if c.metric == "us_core_cpi_mom")
    assert pair.status == "conflicting_vintage" and pair.difference_pp is None
    assert set(pair.alternative_forecast_ids) == {one.forecast_id, two.forecast_id}
    assert {c.value for c in event.forecasts} == {Decimal("0.2"), Decimal("0.4")}


async def test_multi_reference_periods_at_same_event_require_explicit_forecast_period(publisher):
    await add_actual(publisher, month="2026-08", at=NOW - timedelta(minutes=1))
    await add_actual(publisher)
    await add_forecast(publisher)
    result = await service(publisher).read(**request())
    pair = next(c for c in release(result.current).comparisons if c.metric == "us_core_cpi_mom")
    assert pair.status == "ambiguous_event" and pair.difference_pp is None


@pytest.mark.parametrize(
    "change,code,status",
    [
        ({"as_of": NOW + timedelta(seconds=1)}, "future_cutoff", 422),
        ({"previous_as_of": NOW + timedelta(seconds=1)}, "previous_cutoff_invalid", 422),
        ({"previous_four_hour_snapshot_id": "missing"}, "previous_cutoff_required", 422),
        ({"four_hour_snapshot_id": "missing"}, "price_not_known", 404),
        ({"product": "SWAP"}, "price_scope_invalid", 422),
    ],
)
async def test_clock_market_and_price_identity_validation(publisher, change, code, status):
    four, _ = await add_prices(publisher)
    with pytest.raises(MacroAnalysisError, match=code) as failure:
        await service(publisher).read(**request(four, **change))
    assert failure.value.status == status


async def test_unused_price_revision_does_not_change_macro_reaction_but_close_revision_does(
    publisher,
):
    at = NOW - timedelta(minutes=2)
    await add_actual(publisher, at=at)
    four, _ = await add_prices(publisher, at=at)
    revised, _ = await add_prices(
        publisher, at=NOW - timedelta(minutes=1), revise={"volume": Decimal("999")}
    )
    before = await service(publisher).read(**request(four, as_of=at))
    unchanged = await service(publisher).read(**request(revised))
    assert frame_change(before.current, unchanged.current) == "same_evidence"
    actual, _ = await add_prices(
        publisher, revise={"close": Decimal("111"), "high": Decimal("112")}
    )
    changed = await service(publisher).read(**request(actual))
    assert frame_change(before.current, changed.current) == "price_window_input_revised"


async def test_window_completion_is_distinct_from_late_price_coverage(publisher):
    previous = CPI.replace(hour=13, minute=0)
    current = CPI.replace(hour=17, minute=0)
    await add_actual(publisher, at=previous)
    early, _ = await add_prices(publisher, at=previous, close=CPI.replace(hour=12, minute=0))
    later, _ = await add_prices(publisher, at=current, close=CPI.replace(hour=16, minute=0))
    result = await service(publisher).read(
        **request(
            later,
            as_of=current,
            previous_as_of=previous,
            previous_four_hour_snapshot_id=early.snapshot_id,
        )
    )
    assert release(result.previous).reactions[0].status == "not_yet_closed"
    assert release(result.current).reactions[0].status == "observed"
    assert result.change_kind == "price_window_completed"
    late = await service(publisher).read(**request(later, previous_as_of=current))
    assert late.change_kind == "coverage_changed"


async def test_same_cutoff_cannot_hide_different_price_inputs(publisher):
    await add_actual(publisher)
    first, _ = await add_prices(publisher)
    second, _ = await add_prices(publisher, revise={"close": Decimal("111")})
    result = await service(publisher).read(
        **request(
            second,
            previous_as_of=NOW,
            previous_four_hour_snapshot_id=first.snapshot_id,
        )
    )
    assert result.change_kind == "price_window_input_revised"
    same = await service(publisher).read(
        **request(
            first,
            previous_as_of=NOW,
            previous_four_hour_snapshot_id=first.snapshot_id,
        )
    )
    assert same.change_kind == "same_cutoff"


async def test_current_price_id_cannot_be_passed_as_previously_known(publisher):
    first, _ = await add_prices(publisher)
    with pytest.raises(MacroAnalysisError, match="price_not_known"):
        await service(publisher).read(
            **request(
                first,
                previous_as_of=NOW - timedelta(microseconds=1),
                previous_four_hour_snapshot_id=first.snapshot_id,
            )
        )


async def test_new_future_expectation_has_distinct_observation_change(publisher):
    previous = NOW - timedelta(minutes=1)
    await add_actual(publisher, at=previous)
    await add_forecast(publisher, future=True)
    result = await service(publisher).read(**request(previous_as_of=previous))
    assert result.change_kind == "expectation_observation_changed"


async def test_mixed_components_remain_mixed_instead_of_counted_as_votes(publisher):
    await add_actual(publisher)
    packet = expectation_packet(value="0.4")
    packet["observed_at"] = NOW.isoformat()
    packet["source_text"] += " CPI m/m forecast 0.2%."
    packet["measures"].append(
        dict(
            metric="us_cpi_mom",
            source_label="CPI m/m",
            series="all_items",
            change="mom",
            adjustment="SA",
            value="0.2",
            source_excerpt="CPI m/m forecast 0.2%.",
            locator="Second fixture row",
        )
    )
    await MacroExpectationService(
        publisher.database, publisher.documents, clock=lambda: NOW
    ).publish(packet)
    result = await service(publisher).read(**request())
    event = release(result.current)
    assert event.classification == "mixed_components" and len(event.forecasts) == 2
    assert {c.classification for c in event.comparisons} == {"above", "below", "unavailable"}


async def test_stale_actual_retains_readable_head_without_poisoning_other_release(publisher):
    first = await add_actual(publisher, at=NOW - timedelta(minutes=1))
    corrupt = await add_actual(publisher, value="0.4")
    await add_actual(publisher, "ppi")
    await add_forecast(publisher)
    publisher.documents._path(corrupt.receipt.input_document).write_bytes(b"broken test fixture")
    result = await service(publisher).read(**request())
    event = release(result.current)
    assert event.classification == "stale" and event.actual_head.status == "stale"
    assert {m.import_id for m in event.actual_head.measures} == {first.receipt.import_id}
    assert all(c.difference_pp is None for c in event.comparisons)
    assert release(result.current, "ppi").actual_head.status == "ready"
    assert result.current.source_errors == ("cpi_actual_head_degraded",)


async def test_wrong_release_time_retains_forecast_witness_but_never_pairs(publisher):
    await add_actual(publisher)
    packet = expectation_packet()
    packet.update(
        scheduled_at="2026-10-15T12:30:00Z",
        release_source_url="https://www.bls.gov/news.release/archives/cpi_10152026.htm",
    )
    await MacroExpectationService(
        publisher.database, publisher.documents, clock=lambda: NOW
    ).publish(packet)
    result = await service(publisher).read(**request())
    event = release(result.current)
    pair = next(c for c in event.comparisons if c.metric == "us_core_cpi_mom")
    assert (
        pair.status == "scope_mismatch" and pair.difference_pp is None and pair.forecast_id is None
    )
    assert len(pair.alternative_forecast_ids) == 1 and len(event.forecasts) == 1
    assert event.classification == "actual_only"


@pytest.mark.parametrize(
    "fault", ["difference", "actual_ref", "market", "future_reaction", "import_refs"]
)
async def test_output_contract_rejects_inconsistent_composition(publisher, fault):
    await add_actual(publisher)
    await add_forecast(publisher)
    four, _ = await add_prices(publisher)
    result = await service(publisher).read(**request(four))
    value = result.model_dump(mode="json")
    event = value["current"]["events"][0]
    if fault == "difference":
        next(c for c in event["comparisons"] if c["status"] == "paired")["difference_pp"] = "100"
    elif fault == "actual_ref":
        event["comparisons"][0]["actual_fact_id"] = "missing"
    elif fault == "market":
        value["product"] = "SWAP"
    elif fault == "future_reaction":
        event["reactions"][0]["source_published_at"] = (NOW + timedelta(seconds=1)).isoformat()
    else:
        value["current"]["release_import_ids"] = []
    with pytest.raises(ValidationError):
        ResearchMacroAnalysis.model_validate(value)
