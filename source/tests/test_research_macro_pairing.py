"""Survey/calendar scope, vintages and knowledge are independent of actuals."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from test_research_macro_expectations import expectation_packet
from test_research_macro_release_heads import complete_packet
from test_research_publication import publisher as publisher

from app.schemas.research_macro_release_context import MacroForecastCandidate
from app.services.research_macro_expectations import MacroExpectationService
from app.services.research_macro_import import MacroReleaseImportService
from app.services.research_macro_pairing import curated_candidates, pair_measure, pre_basis
from app.services.research_macro_release_heads import known_release_head

NOW = datetime(2026, 10, 22, tzinfo=UTC)
EVENT = datetime(2026, 10, 14, 12, 30, tzinfo=UTC)


def candidate(value="0.2", **changes):
    fields = dict(
        forecast_id="research-forecast:" + "a" * 64,
        provider="investing_calendar",
        metric="us_core_cpi_mom",
        reference_month="2026-09",
        period_basis="linked_official_release",
        series="less_food_energy",
        change="mom",
        adjustment="SA",
        value=value,
        scheduled_at=EVENT,
        known_at=NOW - timedelta(minutes=1),
        source_published_on="2026-10-12",
        source_snapshot_at="2026-10-12T17:10:00Z",
        source_url="https://www.investing.com/news/economy-news/test-123456",
        source_kind="curated_tool_extract",
        survey_method="not_exposed",
        input_document="b" * 64,
        source_document_sha256="c" * 64,
    )
    fields.update(changes)
    return MacroForecastCandidate(**fields)


@pytest.fixture
async def actual(publisher):
    await MacroReleaseImportService(
        publisher.database, publisher.documents, clock=lambda: NOW
    ).publish(complete_packet())
    head = await known_release_head(publisher.database, publisher.documents, "cpi", NOW)
    return next(m for m in head.measures if m.record.fact.metric == "us_core_cpi_mom")


@pytest.mark.parametrize(
    "value,classification,difference",
    [
        ("0.2", "above", "0.1"),
        ("0.3", "in_line", "0"),
        ("0.4", "below", "-0.1"),
        ("-0.2", "above", "0.5"),
        ("0", "above", "0.3"),
    ],
)
async def test_actual_minus_independent_forecast_preserves_zero_and_negative(
    actual, value, classification, difference
):
    result = pair_measure(actual, [candidate(value)], metric="us_core_cpi_mom", as_of=NOW)
    assert result.status == "paired" and result.classification == classification
    assert result.difference_pp == Decimal(difference)
    assert (
        result.pre_release_basis == "source_reported" and result.system_knowledge == "after_release"
    )
    assert isinstance(result.model_dump(mode="json")["difference_pp"], str)


@pytest.mark.parametrize(
    "change,status",
    [
        ({"scheduled_at": EVENT + timedelta(days=1)}, "scope_mismatch"),
        ({"reference_month": "2026-08"}, "scope_mismatch"),
        ({"source_published_on": None, "source_snapshot_at": None}, "unproven_pre_release"),
        ({"source_published_on": "2026-10-15"}, "unproven_pre_release"),
        ({"source_snapshot_at": EVENT + timedelta(seconds=1)}, "unproven_pre_release"),
        ({"value": None}, "missing_forecast_value"),
    ],
)
async def test_no_numeric_surprise_without_matching_scope_and_pre_release_evidence(
    actual, change, status
):
    result = pair_measure(actual, [candidate(**change)], metric="us_core_cpi_mom", as_of=NOW)
    assert result.status == status and result.difference_pp is None
    assert result.classification == "unavailable"


async def test_first_system_known_pre_release_is_preferred_to_late_reported_revision(actual):
    old = candidate(
        "0.2",
        known_at=EVENT - timedelta(hours=1),
        source_published_on=None,
        source_snapshot_at=None,
    )
    late = candidate(
        "0.5",
        forecast_id="research-forecast:" + "d" * 64,
        source_snapshot_at=EVENT - timedelta(minutes=1),
    )
    result = pair_measure(actual, [late, old], metric="us_core_cpi_mom", as_of=NOW)
    assert result.selected == old and result.pre_release_basis == "system_observed"
    assert result.difference_pp == Decimal("0.1") and result.vintage_disagreement


async def test_conflicting_same_provider_vintage_never_resolved_by_hash(actual):
    one = candidate()
    two = candidate("0.4", forecast_id="research-forecast:" + "d" * 64, known_at=NOW)
    result = pair_measure(actual, [one, two], metric="us_core_cpi_mom", as_of=NOW)
    assert result.status == "conflicting_vintage" and result.difference_pp is None


async def test_new_pre_release_observation_without_provider_vintage_can_legitimately_change(actual):
    one = candidate(
        "0.2", known_at=EVENT - timedelta(days=1), source_snapshot_at=None, source_published_on=None
    )
    two = candidate(
        "0.4",
        forecast_id="research-forecast:" + "d" * 64,
        known_at=EVENT - timedelta(minutes=1),
        source_snapshot_at=None,
        source_published_on=None,
    )
    result = pair_measure(actual, [one, two], metric="us_core_cpi_mom", as_of=NOW)
    assert result.selected == two and result.status == "paired"
    assert result.difference_pp == Decimal("-0.1")


async def test_stale_actual_and_ambiguous_multi_period_release_do_not_create_surprise(actual):
    for kwargs, status in [
        ({"actual_stale": True}, "stale_actual"),
        ({"ambiguous_event": True}, "ambiguous_event"),
    ]:
        result = pair_measure(actual, [candidate()], metric="us_core_cpi_mom", as_of=NOW, **kwargs)
        assert result.status == status and result.difference_pp is None
    explicit = candidate(period_basis="explicit_source_period")
    assert (
        pair_measure(
            actual, [explicit], metric="us_core_cpi_mom", as_of=NOW, ambiguous_event=True
        ).status
        == "paired"
    )


async def test_no_backfill_of_actual_or_forecast_into_old_cutoff(actual):
    before = EVENT - timedelta(seconds=1)
    assert (
        pair_measure(actual, [candidate()], metric="us_core_cpi_mom", as_of=before).status
        == "unavailable"
    )
    forecast = candidate(known_at=before, source_published_on=None, source_snapshot_at=None)
    result = pair_measure(actual, [forecast], metric="us_core_cpi_mom", as_of=before)
    assert result.status == "forecast_only" and result.actual is None
    assert result.difference_pp is None


def test_unzoned_publisher_day_does_not_become_precise_utc_midnight():
    row = candidate(source_published_on="2026-10-13", source_snapshot_at=None)
    assert pre_basis(row, EVENT) == "not_proven"  # Latest possible publication is Oct14 14:00 UTC.
    assert pre_basis(candidate(source_published_on="2026-10-12"), EVENT) == "source_reported"


async def test_curated_source_roundtrip_preserves_named_calendar_without_survey_upgrade(
    publisher, actual
):
    service = MacroExpectationService(publisher.database, publisher.documents, clock=lambda: NOW)
    record = await service.publish(expectation_packet())
    rows = curated_candidates(await service.page("cpi"))
    result = pair_measure(actual, rows, metric="us_core_cpi_mom", as_of=NOW)
    assert (
        result.selected.forecast_id == record.forecast_id
        and result.selected.survey_method == "not_exposed"
    )
    assert result.selected.source_kind == "curated_tool_extract"
    assert (
        result.comparison_basis == "specific_provider_snapshot_not_asserted_final_market_consensus"
    )
