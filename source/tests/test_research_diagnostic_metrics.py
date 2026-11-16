"""Complete-grid denominators and matched families, including entire missing batches."""

from decimal import Decimal, localcontext

import pytest
from test_research_diagnostic_engine import AT, protocol, source

from app.services.research_diagnostic_engine import DiagnosticEngine
from app.services.research_diagnostic_metrics import diagnostic_metrics


@pytest.fixture(scope="module")
def prepared():
    registered = protocol(minimum_time_groups=1)
    inputs = (source(), source("1d"))
    engine = DiagnosticEngine(
        registered, {v.history.series.key: v for v in inputs}, evaluated_at=AT
    )
    batches, offset = [], 0
    while True:
        item = engine.batch(offset=offset, limit=64)
        batches.append(item)
        if item.next_offset is None:
            break
        offset = item.next_offset
    return engine, tuple(batches)


def report(engine, batches):
    return diagnostic_metrics(
        engine.protocol, batches, dataset_hash=engine.dataset_hash, evaluated_at=AT
    )


def test_missing_whole_inventory_is_unknown_not_zero_and_counts_all_native_closes():
    engine = DiagnosticEngine(protocol(), {}, evaluated_at=AT)
    result = report(engine, ())
    assert result.grid_candidates == 216 and result.received_candidates == 0
    for split in result.splits.values():
        assert split.grid_candidates == 72 and split.missing_candidates == 72
        assert split.purged_candidates == 7 and split.primary_subsample.expected_candidates == 9
        assert split.status == "inventory_incomplete"
        for arm in split.all_nonpurged.arms.values():
            assert arm.opportunities == 65 and arm.unknown == 65 and arm.known == 0
            assert (
                arm.known_mean_net_return_percent
                is arm.all_opportunity_mean_net_return_percent
                is None
            )


def test_complete_grid_keeps_nontrades_and_declares_dependence(prepared):
    engine, batches = prepared
    result = report(engine, batches)
    assert result.received_candidates == result.grid_candidates == 216
    assert result.cohort == "retrospective_archive_prefix_not_pit"
    assert result.portfolio_pnl_evaluation == "not_evaluated" and result.authority == "none"
    for split in result.splits.values():
        assert split.missing_candidates == 0 and split.primary_time_groups == 9
        assert split.status == "insufficient_trades"
        assert split.all_nonpurged.dependence == "overlapping_not_independent"
        assert split.primary_subsample.dependence == "independence_not_established"
        observation = split.all_nonpurged.price_outcomes
        assert observation.known == 65 and observation.unknown == 0
        assert sum(observation.terminal_close_location_counts.values()) == 65
        assert observation.known_mean_high_low_range_over_frozen_atr > 0
        for arm in split.all_nonpurged.arms.values():
            assert arm.known == arm.opportunities == 65 and arm.unknown == 0
            assert arm.all_opportunity_mean_net_return_percent == 0
            assert arm.trades == arm.winning_trades == 0
            assert arm.entry_attempts == 0
            assert arm.trade_count_basis == "completed_candidate_paths_not_entry_attempts"


def test_omitted_batch_stays_in_denominator_not_an_improved_report(prepared):
    engine, batches = prepared
    result = report(engine, (batches[0], *batches[2:]))
    assert result.received_candidates == 152
    assert result.splits["development"].missing_candidates == 8
    assert result.splits["validation"].missing_candidates == 56
    for name in ("development", "validation"):
        assert result.splits[name].status == "inventory_incomplete"
        assert (
            result.splits[name]
            .all_nonpurged.arms["price_breakout"]
            .all_opportunity_mean_net_return_percent
            is None
        )
        assert (
            result.splits[name]
            .all_nonpurged.comparisons["compression_breakout"]
            .all_opportunity_mean_delta_percentage_points
            is None
        )


def test_duplicate_or_wrong_bound_batch_cannot_count_twice(prepared):
    engine, batches = prepared
    with pytest.raises(ValueError, match="received_twice"):
        report(engine, (*batches, batches[0]))
    bad = batches[0].model_copy(update={"dataset_hash": "c" * 64})
    with pytest.raises(ValueError, match="identity_mismatch"):
        report(engine, (bad, *batches[1:]))


def test_modified_grid_selection_cannot_move_outcomes_to_primary_sample(prepared):
    engine, batches = prepared
    first = batches[0]
    overlapping = first.candidates[1].model_copy(update={"primary_selection": "selected"})
    bad = first.model_copy(
        update={"candidates": (first.candidates[0], overlapping, *first.candidates[2:])}
    )
    with pytest.raises(ValueError, match="grid_identity_mismatch"):
        report(engine, (bad, *batches[1:]))


def test_all_report_amounts_are_exact_decimals_or_strings(prepared):
    result = report(*prepared).model_dump(mode="json")

    def check(value):
        assert not isinstance(value, float)
        if isinstance(value, dict):
            for item in value.values():
                check(item)
        if isinstance(value, list):
            for item in value:
                check(item)

    check(result)


def test_unknown_family_cell_does_not_become_nontrade_zero(prepared):
    engine, batches = prepared
    row = batches[0].candidates[0]
    arms = tuple(
        arm.model_copy(update={"status": "source_unavailable", "net_return_percent": None})
        if arm.family == "compression_breakout"
        else arm
        for arm in row.arms
    )
    bad = batches[0].model_copy(
        update={"candidates": (row.model_copy(update={"arms": arms}), *batches[0].candidates[1:])}
    )
    split = report(engine, (bad, *batches[1:])).splits["development"]
    assert split.status == "coverage_incomplete"
    assert split.all_nonpurged.arms["compression_breakout"].unknown == 1
    pair = split.all_nonpurged.comparisons["compression_breakout"]
    assert pair.complete_pairs == 64 and pair.unknown_pairs == 1
    assert pair.all_opportunity_mean_delta_percentage_points is None
    with localcontext() as context:
        context.prec = 416
        assert pair.known_mean_delta_percentage_points == Decimal(0) / 64
