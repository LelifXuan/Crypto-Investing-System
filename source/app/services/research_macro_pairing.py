"""Pair one official measure with a named forecast vintage, without voting."""

from datetime import UTC, datetime, time, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction

from app.schemas.research import ResearchHistory
from app.schemas.research_macro_release_context import MacroForecastCandidate, MacroSurprisePair


def curated_candidates(page):
    result = []
    for record in page.records:
        forecast = record.forecast
        for measure in forecast.measures:
            result.append(
                MacroForecastCandidate(
                    forecast_id=record.forecast_id,
                    provider=forecast.provider,
                    metric=measure.metric,
                    reference_month=forecast.reference_month,
                    period_basis=forecast.period_basis,
                    series=measure.series,
                    change=measure.change,
                    adjustment=measure.adjustment,
                    value=measure.value,
                    scheduled_at=forecast.scheduled_at,
                    known_at=record.recorded_at,
                    source_published_at=forecast.source_published_at,
                    source_published_on=forecast.source_published_on.isoformat()
                    if forecast.source_published_on
                    else None,
                    source_snapshot_at=forecast.source_snapshot_at,
                    source_url=forecast.source_url,
                    source_kind="curated_tool_extract",
                    survey_method=forecast.survey_method,
                    input_document=forecast.input_document,
                    source_document_sha256=forecast.source_document_sha256,
                )
            )
    return result


def publication_upper(candidate):
    if candidate.source_published_at is not None:
        return candidate.source_published_at
    if candidate.source_published_on is not None:
        # Do not interpret an unzoned publisher day as UTC midnight. The last
        # possible time in a global UTC-14 zone is deliberately conservative.
        day = candidate.source_published_on
        return datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC) + timedelta(hours=14)
    return None


def pre_basis(candidate, event_time):
    if candidate.known_at < event_time:
        return "system_observed"
    published = publication_upper(candidate)
    if (
        published is not None
        and published < event_time
        and (candidate.source_snapshot_at is None or candidate.source_snapshot_at < event_time)
    ):
        return "source_reported"
    return "not_proven"


def pair_measure(actual, candidates, *, metric, as_of, actual_stale=False, ambiguous_event=False):
    as_of = ResearchHistory.aware_utc(as_of)
    if (
        actual is not None
        and max(
            actual.record.recorded_at,
            actual.record.fact.available_at,
            actual.record.fact.event_time,
        )
        > as_of
    ):
        actual = None
    candidates = [c for c in candidates if c.metric == metric and c.known_at <= as_of]
    event = actual.record.fact.event_time if actual else None
    relevant = []
    mismatched = []
    for candidate in candidates:
        if actual is None:
            relevant.append(candidate)
            continue
        month = actual.record.fact.metadata["reference_month"]
        if candidate.scheduled_at != event or candidate.reference_month not in {None, month}:
            mismatched.append(candidate)
            continue
        relevant.append(candidate)
    # Only distinct provider/vintage states enter the compact reading. Later
    # reobservations of an unchanged expectation do not manufacture new votes.
    chosen = {}
    for candidate in relevant:
        basis = pre_basis(candidate, event or candidate.scheduled_at)
        key = candidate.provider, basis
        vintage = (
            candidate.known_at
            if basis == "system_observed"
            else candidate.source_snapshot_at or publication_upper(candidate) or candidate.known_at
        )
        prior = chosen.get(key)
        if prior is None or (vintage, candidate.known_at, candidate.forecast_id) > (
            prior[0],
            prior[1].known_at,
            prior[1].forecast_id,
        ):
            chosen[key] = (vintage, candidate)
    relevant = [v[1] for v in chosen.values()]
    rank = {"system_observed": 2, "source_reported": 1, "not_proven": 0}
    relevant.sort(
        key=lambda c: (
            rank[pre_basis(c, event or c.scheduled_at)],
            c.known_at
            if pre_basis(c, event or c.scheduled_at) == "system_observed"
            else c.source_snapshot_at or publication_upper(c) or c.known_at,
            c.provider,
            c.forecast_id,
        ),
        reverse=True,
    )
    selected = next((c for c in relevant if c.value is not None), relevant[0] if relevant else None)
    basis = pre_basis(selected, event or selected.scheduled_at) if selected else "not_proven"
    system = (
        "unavailable"
        if not selected
        else "before_release"
        if selected.known_at < (event or selected.scheduled_at)
        else "after_release"
    )
    status = (
        "unavailable"
        if actual is None and selected is None
        else "forecast_only"
        if actual is None
        else "actual_only"
        if selected is None
        else "stale_actual"
        if actual_stale
        else "ambiguous_event"
        if ambiguous_event and selected.period_basis != "explicit_source_period"
        else "missing_forecast_value"
        if selected.value is None
        else "unproven_pre_release"
        if basis == "not_proven"
        else "paired"
    )
    if not selected and mismatched:
        status = "scope_mismatch"
        relevant = sorted(mismatched, key=lambda c: (c.known_at, c.forecast_id), reverse=True)[:12]
    # Two different values at the same highest-quality provider snapshot cannot
    # be resolved by a hash ordering. Keep the conflict, no numeric surprise.
    tied = [
        c
        for c in candidates
        if selected is not None
        and c.provider == selected.provider
        and c.scheduled_at == selected.scheduled_at
        and c.reference_month == selected.reference_month
        and c.source_snapshot_at == selected.source_snapshot_at
        and c.source_published_at == selected.source_published_at
        and c.source_published_on == selected.source_published_on
        and pre_basis(c, event or c.scheduled_at) == basis
        and (basis != "system_observed" or c.known_at == selected.known_at)
    ]
    if status == "paired" and len({c.value for c in tied if c.value is not None}) > 1:
        status = "conflicting_vintage"
        witness = next(c for c in tied if c.value is not None and c.value != selected.value)
        if witness not in relevant:
            relevant.append(witness)
    difference = None
    classification = "unavailable"
    if status == "paired":
        exact = Fraction(actual.record.fact.values["actual"]) - Fraction(selected.value)
        with localcontext() as ctx:
            ctx.prec = 64
            ctx.rounding = ROUND_HALF_EVEN
            difference = Decimal(exact.numerator) / Decimal(exact.denominator)
        classification = "above" if difference > 0 else "below" if difference < 0 else "in_line"
    return MacroSurprisePair(
        metric=metric,
        status=status,
        actual=actual,
        selected=selected,
        alternatives=tuple(relevant[:12]),
        pre_release_basis=basis,
        system_knowledge=system,
        difference_pp=difference,
        classification=classification,
        vintage_disagreement=len({c.value for c in relevant if c.value is not None}) > 1,
    )
