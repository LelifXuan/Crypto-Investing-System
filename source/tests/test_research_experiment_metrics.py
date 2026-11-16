from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_research_strategy_levels import costs, parameters
from test_research_strategy_sources import filters

from app.schemas.research import ResearchSeries
from app.schemas.research_strategy import strategy_payload_hash
from app.schemas.research_strategy_aggregate import StrategyAggregateCost
from app.schemas.research_strategy_experiment import (
    ExperimentArm,
    ExperimentOutcome,
    ExperimentRegistration,
    ResearchExperimentProtocol,
)
from app.services.research_strategy_experiment_metrics import experiment_metrics

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def aggregate_costs():
    return StrategyAggregateCost(round_trip_rate="0.01")


def registration(mode="archive_prefix_diagnostic", **changes):
    windows = {
        name: dict(start=BASE + timedelta(days=start), end=BASE + timedelta(days=end))
        for name, start, end in [
            ("development", 0, 20),
            ("validation", 20, 40),
            ("test", 40, 60),
        ]
    }
    arms = tuple(
        ExperimentArm(
            parameters=parameters(
                family=family,
                confirmation_closes=2 if family == "compression_breakout" else 1,
            ),
            filters=filters(),
        )
        for family in ("price_breakout", "compression_breakout", "left_trial")
    )
    payload = dict(
        campaign_id=uuid4(),
        declared_previous_attempts=0,
        cohort=mode,
        universe=(ResearchSeries(asset="BTC", product="SPOT", timeframe="4h"),),
        arms=arms,
        costs=aggregate_costs(),
        direction="long",
        formation_window_days=14,
        common_risk_budget_usdt="100",
        maximum_outcome_bars=30,
        embargo_bars=0,
        minimum_time_groups=3,
        **windows,
    )
    protocol = ResearchExperimentProtocol.model_validate(payload | changes)
    return ExperimentRegistration(
        recorded_at=BASE + timedelta(days=61)
        if mode == "archive_prefix_diagnostic"
        else BASE + timedelta(days=39),
        protocol=protocol,
    )


def row(
    family="price_breakout",
    *,
    episode="a",
    days=42,
    net="100",
    status="completed",
    **changes,
):
    return ExperimentOutcome.model_validate(
        dict(
            episode_id=episode * 64,
            arm=family,
            parameters_hash=strategy_payload_hash(
                parameters(
                    family=family,
                    confirmation_closes=2 if family == "compression_breakout" else 1,
                )
            ),
            filters_hash=strategy_payload_hash(filters()),
            costs_hash=strategy_payload_hash(aggregate_costs()),
            direction="long",
            simulation_version="aggregate-strategy-simulation-v1",
            common_risk_budget_usdt="100",
            series=ResearchSeries(asset="BTC", product="SPOT", timeframe="4h"),
            price_snapshot_id="research-price:" + "d" * 64,
            decision_at=BASE + timedelta(days=days),
            inputs_known_at=BASE + timedelta(days=days - 1),
            outcome_known_at=BASE + timedelta(days=days + 2),
            outcome_end_at=BASE + timedelta(days=days + 1),
            status=status,
            net_pnl_scenario=net,
        )
        | changes
    )


def test_matched_nontrade_is_zero_but_does_not_inflate_trade_win_rate():
    reg = registration()
    rows = [
        row(),
        row(
            "compression_breakout",
            net="0",
            status="no_trade",
            no_trade_reason="qualification_false",
        ),
        row("left_trial", net="-50"),
    ]
    report = experiment_metrics(reg, rows, as_of=BASE + timedelta(days=62))
    test = report["splits"]["test"]
    compressed = test["arms"]["compression_breakout"]
    assert compressed["known_net_sum"] == "0" and compressed["trades"] == 0
    assert compressed["winning_trades"] == 0 and compressed["no_trade"] == 1
    assert test["paired_comparisons"]["compression_breakout"]["mean_delta_per_common_risk"] == "-1"
    assert test["paired_comparisons"]["left_trial"]["mean_delta_per_common_risk"] == "-1.5"
    assert (
        test["status"] == "insufficient_sample"
        and report["probability_evaluation"] == "not_calibrated"
    )


def test_missing_or_ambiguous_arm_never_becomes_zero_total():
    rows = [row(), row("compression_breakout", status="ambiguous", net=None)]
    test = experiment_metrics(registration(), rows, as_of=BASE + timedelta(days=62))["splits"][
        "test"
    ]
    assert test["arms"]["compression_breakout"]["all_opportunity_net"] is None
    assert test["arms"]["left_trial"]["unknown"] == 1
    assert test["paired_comparisons"]["compression_breakout"]["net_delta_on_complete_pairs"] is None


def test_archive_late_knowledge_stays_diagnostic_and_is_rejected_from_pit():
    late = row(inputs_known_at=BASE + timedelta(days=44))
    diagnostic = experiment_metrics(registration(), [late], as_of=BASE + timedelta(days=62))
    assert diagnostic["cohort"] == "archive_prefix_diagnostic"
    with pytest.raises(ValueError, match="late_archive"):
        experiment_metrics(registration("prospective_pit"), [late], as_of=BASE + timedelta(days=62))


def test_boundary_purge_uses_frozen_horizon_even_when_winning_trade_exited_early():
    short = row(
        days=58,
        outcome_end_at=BASE + timedelta(days=58, hours=1),
        outcome_known_at=BASE + timedelta(days=58, hours=2),
    )
    test = experiment_metrics(registration(), [short], as_of=BASE + timedelta(days=62))["splits"][
        "test"
    ]
    assert test["episodes"] == 0 and test["purged_by_registered_clock"] == 1


def test_overlapping_episodes_are_one_time_group_and_unknowns_remain_counted():
    rows = [
        row(episode="a", days=42),
        row(episode="b", days=43),
        row(episode="c", days=51),
    ]
    test = experiment_metrics(registration(), rows, as_of=BASE + timedelta(days=62))["splits"][
        "test"
    ]
    assert test["episodes"] == 3 and test["non_overlapping_time_groups"] == 2
    assert test["arms"]["left_trial"]["unknown"] == 3
    assert test["statistical_independence"] == "not_established"


def test_float_money_naive_time_conflicting_exit_and_duplicate_cells_are_rejected():
    with pytest.raises(ValidationError):
        row(net=0.1)
    with pytest.raises(ValidationError):
        row(decision_at=datetime(2026, 2, 12))
    reg = registration()
    arms = list(reg.protocol.arms)
    arms[1] = ExperimentArm(
        parameters=parameters(family="compression_breakout", holding_bars=13),
        filters=filters(),
    )
    with pytest.raises(ValidationError, match="common_exit"):
        registration(arms=arms)
    with pytest.raises(ValueError, match="duplicate_episode_arm"):
        experiment_metrics(reg, [row(), row()], as_of=BASE + timedelta(days=62))


def test_future_outcomes_and_incomplete_windows_are_explicit():
    with pytest.raises(ValueError, match="not_known"):
        experiment_metrics(
            registration("prospective_pit"), [row()], as_of=BASE + timedelta(days=42)
        )
    report = experiment_metrics(
        registration("prospective_pit"), [row()], as_of=BASE + timedelta(days=45)
    )
    assert report["splits"]["test"]["status"] == "incomplete_window"


def test_prospective_registration_cannot_be_backdated_into_an_existing_result_window():
    with pytest.raises(ValidationError, match="test_must_follow_registration"):
        ExperimentRegistration(
            recorded_at=BASE + timedelta(days=50),
            protocol=registration("prospective_pit").protocol,
        )


@pytest.mark.parametrize(
    "change",
    [
        dict(costs_hash="e" * 64),
        dict(parameters_hash="e" * 64),
        dict(filters_hash="e" * 64),
        dict(common_risk_budget_usdt="101"),
        dict(direction="short"),
        dict(simulation_version="strategy-execution-simulation-v1"),
    ],
)
def test_registered_costs_parameters_and_common_risk_cannot_be_swapped(change):
    with pytest.raises(ValueError, match="registered_parameters_costs_or_risk_mismatch"):
        experiment_metrics(registration(), [row(**change)], as_of=BASE + timedelta(days=62))


def test_bundled_and_legacy_experiments_remain_separate():
    aggregate = experiment_metrics(registration(), [row()], as_of=BASE + timedelta(days=62))
    assert aggregate["costs"]["round_trip_rate"] == "0.01"
    assert aggregate["simulation_version"] == "aggregate-strategy-simulation-v1"
    old = registration(costs=costs())
    old_row = row(
        costs_hash=strategy_payload_hash(costs()),
        simulation_version="strategy-execution-simulation-v1",
    )
    legacy = experiment_metrics(old, [old_row], as_of=BASE + timedelta(days=62))
    assert legacy["simulation_version"] == "strategy-execution-simulation-v1"
    assert "round_trip_rate" not in legacy["costs"]
    with pytest.raises(ValueError, match="registered_parameters_costs_or_risk_mismatch"):
        experiment_metrics(old, [row()], as_of=BASE + timedelta(days=62))


def test_unknown_status_counts_and_missing_arms_are_kept_separate():
    rows = [row(status="source_unavailable", net=None)]
    report = experiment_metrics(registration(), rows, as_of=BASE + timedelta(days=62))
    arms = report["splits"]["test"]["arms"]
    assert arms["price_breakout"]["outcome_status_counts"]["source_unavailable"] == 1
    assert arms["left_trial"]["outcome_status_counts"]["missing_arm"] == 1
    assert arms["price_breakout"]["all_opportunity_net"] is None
