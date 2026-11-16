"""Expansion/persistence use the full fixed horizon, never a position's exit cutoff."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_research_diagnostic_engine import AT, protocol, source

from app.schemas.research_diagnostic import DiagnosticPriceOutcome
from app.services.research_diagnostic_engine import DiagnosticEngine
from app.services.research_diagnostic_outcomes import observe_price_outcome


def observed(scale=1, missing=()):
    scale = Decimal(scale)
    bars = {
        i * 1000: SimpleNamespace(
            close=Decimal(value) * scale,
            high=(Decimal(value) + 1) * scale,
            low=(Decimal(value) - 1) * scale,
        )
        for i, value in enumerate((111, 112, 105, 89))
        if i not in missing
    }
    return observe_price_outcome(
        bars,
        SimpleNamespace(lower=90 * scale, upper=110 * scale, atr=10 * scale),
        100 * scale,
        stamp=0,
        duration=1000,
        count=4,
    )


def test_fixed_horizon_extremes_and_consecutive_closes_are_separate_measures():
    result = observed()
    assert result.status == "complete" and result.actual_bars == result.expected_bars == 4
    assert result.high_low_range_over_frozen_atr == Decimal("2.5")
    assert result.maximum_absolute_close_change_over_frozen_atr == Decimal("1.2")
    assert (result.longest_upper_close_run, result.longest_lower_close_run) == (2, 1)
    assert result.terminal_close_location == "below"
    assert result.basis == "observation_window_not_position_path"
    assert observed(100) == result


def test_missing_observation_is_unknown_instead_of_using_a_shorter_favorable_window():
    result = observed(missing=(1,))
    assert result.status == "coverage_gap" and result.actual_bars == 3
    assert result.high_low_range_over_frozen_atr is None
    assert result.maximum_absolute_close_change_over_frozen_atr is None
    assert result.longest_upper_close_run is result.longest_lower_close_run is None
    assert result.terminal_close_location is None


def test_outcome_changes_with_future_prices_but_formation_and_entry_geometry_do_not():
    registered = protocol()
    primary, initial = source("1d"), source()
    sources = {value.history.series.key: value for value in (initial, primary)}
    first = DiagnosticEngine(registered, sources, evaluated_at=AT).batch(limit=1).candidates[0]
    cutoff = int(first.decision_at.timestamp()) * 1000
    changed = source(tail_change_at=cutoff + 14400000)
    sources[changed.history.series.key] = changed
    second = DiagnosticEngine(registered, sources, evaluated_at=AT).batch(limit=1).candidates[0]
    assert first.formation == second.formation
    assert [a.geometry for a in first.arms] == [a.geometry for a in second.arms]
    assert first.price_outcome.status == second.price_outcome.status == "complete"
    assert first.price_outcome != second.price_outcome


@pytest.mark.parametrize(
    "changes",
    [dict(actual_bars=3), dict(longest_upper_close_run=5), dict(status="coverage_gap")],
)
def test_outcome_cannot_claim_full_horizon_from_partial_or_impossible_counts(changes):
    raw = observed().model_dump(mode="json") | changes
    with pytest.raises(ValueError):
        DiagnosticPriceOutcome.model_validate(raw)
