"""Coverage gaps cannot be hidden by outer bounds or another venue's history."""

from datetime import timedelta

import pytest
from test_execution_basis_contracts import NOW, command, coverage

from app.schemas.execution_basis import StoredBasis
from app.services.execution_basis_coverage import assess_selected_coverage


def claim(start, finish, *, source="venue-a", name="f", known=None, **changes):
    values = dict(
        source=source,
        coverage_id=name,
        from_exclusive=NOW + timedelta(hours=start),
        through_inclusive=NOW + timedelta(hours=finish),
    )
    values.update(changes)
    fact = command(coverage(**values)).fact
    return StoredBasis(
        fact_id=name,
        sequence=1,
        fact=fact,
        known_at=known or NOW + timedelta(days=1),
        recorded_by="synthetic-actor",
    )


def assess(rows=(), **changes):
    options = dict(
        account_id="a",
        stream="FILLS",
        scope_id="btc-linear-v1",
        required_sources=("venue-a",),
        from_exclusive=NOW,
        through_inclusive=NOW + timedelta(hours=10),
        known_as_of=NOW + timedelta(days=1),
    )
    options.update(changes)
    return assess_selected_coverage(rows, **options)


def test_contiguous_and_nested_intervals_cover_exact_open_closed_period():
    result = assess((claim(0, 4), claim(4, 10, name="g"), claim(2, 3, name="nested")))
    assert result.declarations_cover_interval
    assert result.sources[0].gaps == ()
    assert set(result.sources[0].selected_visible_fact_ids) == {"f", "g", "nested"}
    assert result.source_validation == "importer_asserted" and result.formula_version


def test_outer_bounds_do_not_hide_internal_gap():
    result = assess((claim(-2, 4), claim(5, 12, name="g")))
    assert not result.declarations_cover_interval
    (gap,) = result.sources[0].gaps
    assert gap.from_exclusive == NOW + timedelta(hours=4)
    assert gap.through_inclusive == NOW + timedelta(hours=5)


def test_venue_a_history_does_not_cover_venue_b():
    result = assess((claim(0, 10),), required_sources=("venue-a", "venue-b"))
    assert not result.declarations_cover_interval
    assert len(result.sources[1].gaps) == 1
    assert result.sources[1].selected_visible_fact_ids == ()


def test_late_evidence_does_not_fill_earlier_knowledge_gap():
    first = claim(0, 4)
    later = claim(4, 10, name="later", known=NOW + timedelta(days=2))
    assert not assess((first, later)).declarations_cover_interval
    assert assess((first, later), known_as_of=NOW + timedelta(days=2)).declarations_cover_interval


def test_clipping_does_not_count_zero_or_disjoint_intervals():
    result = assess((claim(-2, 0), claim(10, 12, name="future"), claim(3, 3, name="zero")))
    assert not result.declarations_cover_interval
    assert result.sources[0].selected_visible_fact_ids == ()
    assert len(result.sources[0].gaps) == 1


def test_duplicate_same_fact_not_counted_twice_but_conflict_is_rejected():
    row = claim(0, 10)
    assert assess((row, row)).sources[0].selected_visible_fact_ids == ("f",)
    with pytest.raises(ValueError, match="identity_conflict"):
        assess((row, claim(0, 9)))


def test_different_fact_ids_cannot_broaden_same_declaration_identity():
    with pytest.raises(ValueError, match="declaration_identity_conflict"):
        assess((claim(0, 4), claim(4, 10, name="g", coverage_id="f")))


@pytest.mark.parametrize(
    "changes",
    [
        {"account_id": "another"},
        {"scope_id": "another-spec"},
        {"stream": "CASH", "scope_id": "USDT"},
        {"required_sources": ("other",)},
    ],
)
def test_selected_scope_mismatch_is_not_silently_filtered(changes):
    with pytest.raises(ValueError, match="scope_mismatch"):
        assess((claim(0, 10),), **changes)


@pytest.mark.parametrize("sources", [(), ("venue-a", "venue-a"), "venue-a", ("",)])
def test_required_source_set_cannot_be_implicit_empty_duplicate_or_string(sources):
    with pytest.raises(ValueError):
        assess(required_sources=sources)


def test_cash_coverage_does_not_become_fill_coverage():
    row = claim(0, 10, stream="CASH", spec_id=None, currency="USDT")
    result = assess((row,), stream="CASH", scope_id="USDT")
    assert result.declarations_cover_interval
    with pytest.raises(ValueError, match="scope_mismatch"):
        assess((row,))


@pytest.mark.parametrize(
    "changes",
    [
        {"from_exclusive": NOW + timedelta(days=2)},
        {"known_as_of": NOW + timedelta(hours=9)},
        {"through_inclusive": NOW.replace(tzinfo=None)},
        {"stream": "STATEMENT_ROWS"},
    ],
)
def test_invalid_assessment_clock_or_stream_is_rejected(changes):
    with pytest.raises(ValueError):
        assess(**changes)
