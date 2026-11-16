from datetime import timedelta
from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError
from test_research_experiment_metrics import BASE, registration

from app.schemas.research_opportunity_experiment import (
    OpportunityExperimentEpisode,
    OpportunityExperimentOutcome,
    OpportunityExperimentRegistration,
)
from app.schemas.research_strategy import strategy_payload_hash
from app.services.research_opportunity_experiment_metrics import opportunity_experiment_metrics


def opportunity_registration(mode="archive_prefix_diagnostic", **changes):
    raw = registration(mode).model_dump(mode="json")
    protocol = raw["protocol"]
    protocol.pop("common_risk_budget_usdt")
    protocol.pop("primary_result")
    protocol["version"] = "opportunity-experiment-protocol-v1"
    protocol["allocation_policy"] = dict(cap_percent="20")
    for arm in protocol["arms"]:
        params = arm["parameters"]
        params["version"] = "liquid-strategy-parameters-v1"
        params.pop("entry_model")
        params.pop("small_partial_policy")
    protocol.update(changes)
    return OpportunityExperimentRegistration.model_validate(raw)


def episode(reg, *, identity="a", days=42, **changes):
    return OpportunityExperimentEpisode.model_validate(
        dict(
            episode_id=identity * 64,
            series=reg.protocol.universe[0],
            price_snapshot_id="research-price:" + "d" * 64,
            decision_at=BASE + timedelta(days=days),
            inputs_known_at=BASE + timedelta(days=days - 1),
        )
        | changes
    )


def outcome(reg, ep, family="price_breakout", **changes):
    arm = next(a for a in reg.protocol.arms if a.parameters.family == family)
    return OpportunityExperimentOutcome.model_validate(
        ep.model_dump()
        | dict(
            arm=family,
            parameters_hash=strategy_payload_hash(arm.parameters),
            filters_hash=strategy_payload_hash(arm.filters),
            costs_hash=strategy_payload_hash(reg.protocol.costs),
            allocation_policy=reg.protocol.allocation_policy,
            recommended_percent="10"
            if family == "price_breakout"
            else "20"
            if family == "compression_breakout"
            else "5",
            direction=reg.protocol.direction,
            outcome_known_at=BASE + timedelta(days=44),
            outcome_end_at=BASE + timedelta(days=43),
            status="completed",
            net_return_percent="2",
        )
        | changes
    )


def report(reg, episodes, rows, *, at=None):
    return opportunity_experiment_metrics(
        reg, episodes, rows, as_of=at or BASE + timedelta(days=62)
    )


def test_new_protocol_has_no_account_and_old_protocol_keeps_original_units():
    old, new = registration(), opportunity_registration()
    old_hash = strategy_payload_hash(old)
    raw = new.protocol.model_dump(mode="json")
    assert "common_risk_budget_usdt" not in raw and "equity" not in raw and "leverage" not in raw
    assert raw["allocation_policy"]["cap_percent"] == "2E+1"
    assert raw["primary_result"] == "paired_unlevered_normalized_net_return_percent"
    with pytest.raises(ValidationError):
        opportunity_registration(common_risk_budget_usdt="100")
    assert strategy_payload_hash(old) == old_hash and old.protocol.common_risk_budget_usdt == 100


def test_allocation_tiers_do_not_weight_entry_comparison_or_assume_margin_leverage():
    reg = opportunity_registration(minimum_time_groups=1)
    ep = episode(reg)
    rows = [
        outcome(reg, ep),
        outcome(reg, ep, "compression_breakout"),
        outcome(reg, ep, "left_trial"),
    ]
    result = report(reg, [ep], rows)
    split = result["splits"]["test"]
    assert split["status"] == "descriptive_only"
    assert all(a["all_opportunity_mean_net_return_percent"] == "2" for a in split["arms"].values())
    assert all(
        c["all_opportunity_mean_delta_percentage_points"] == "0"
        for c in split["paired_comparisons"].values()
    )
    assert result["portfolio_pnl_evaluation"] == "not_evaluated"
    assert result["allocation_effect"] == "not_evaluated_user_leverage_unknown"
    assert "requires_immutable" in result["cohort_inventory"]


def test_inventory_retains_episode_missing_all_three_arms_and_never_zero_fills_unknowns():
    reg = opportunity_registration(minimum_time_groups=1)
    first, missing = episode(reg), episode(reg, identity="b", days=51)
    rows = [
        outcome(reg, first),
        outcome(reg, first, "compression_breakout", net_return_percent="4"),
    ]
    split = report(reg, [first, missing], rows)["splits"]["test"]
    assert split["episodes"] == 2 and split["status"] == "coverage_incomplete"
    assert split["arms"]["left_trial"]["unknown"] == 2
    assert split["arms"]["price_breakout"]["all_opportunity_mean_net_return_percent"] is None
    pair = split["paired_comparisons"]["compression_breakout"]
    assert pair["complete_pairs"] == 1 and pair["unknown_pairs"] == 1
    assert pair["mean_delta_on_complete_pairs_percentage_points"] == "2"
    assert pair["all_opportunity_mean_delta_percentage_points"] is None


def test_known_nontrade_zero_is_not_a_trade_win_and_stays_in_paired_comparison():
    reg = opportunity_registration()
    ep = episode(reg)
    rows = [
        outcome(reg, ep),
        outcome(
            reg,
            ep,
            "compression_breakout",
            status="no_trade",
            net_return_percent="0",
            no_trade_reason="qualification_false",
            recommended_percent="0",
        ),
    ]
    split = report(reg, [ep], rows)["splits"]["test"]
    arm = split["arms"]["compression_breakout"]
    assert arm["no_trade"] == 1 and arm["winning_trades"] == arm["trades"] == 0
    assert arm["all_opportunity_mean_net_return_percent"] == "0"
    assert (
        split["paired_comparisons"]["compression_breakout"][
            "all_opportunity_mean_delta_percentage_points"
        ]
        == "-2"
    )


@pytest.mark.parametrize(
    "change",
    [
        dict(costs_hash="f" * 64),
        dict(filters_hash="f" * 64),
        dict(parameters_hash="f" * 64),
        dict(direction="short"),
        dict(allocation_policy=dict(cap_percent="10"), recommended_percent="5"),
    ],
)
def test_protocol_bindings_cannot_be_swapped(change):
    reg = opportunity_registration()
    ep = episode(reg)
    with pytest.raises(ValueError, match="registered_terms_mismatch"):
        report(reg, [ep], [outcome(reg, ep, **change)])


def test_late_knowledge_stays_diagnostic_and_missing_inventory_cannot_hide_rows():
    reg = opportunity_registration()
    ep = episode(reg, inputs_known_at=BASE + timedelta(days=44))
    assert report(reg, [ep], [])["cohort"] == "archive_prefix_diagnostic"
    with pytest.raises(ValueError, match="late_archive"):
        report(opportunity_registration("prospective_pit"), [ep], [])
    ep = episode(reg)
    with pytest.raises(ValueError, match="not_in_episode_inventory"):
        report(reg, [], [outcome(reg, ep)])
    with pytest.raises(ValueError, match="duplicate_episode_inventory"):
        report(reg, [ep, ep], [])
    with pytest.raises(ValueError, match="duplicate_episode_arm"):
        report(reg, [ep], [outcome(reg, ep), outcome(reg, ep)])


def test_registered_maximum_horizon_purges_even_if_short_winner_and_groups_overlap():
    reg = opportunity_registration()
    edge = episode(reg, days=58)
    short = outcome(
        reg,
        edge,
        outcome_end_at=BASE + timedelta(days=58, hours=1),
        outcome_known_at=BASE + timedelta(days=59),
    )
    split = report(reg, [edge], [short])["splits"]["test"]
    assert split["episodes"] == 0 and split["purged_by_registered_clock"] == 1
    episodes = [
        episode(reg),
        episode(reg, identity="b", days=43),
        episode(reg, identity="c", days=51),
    ]
    split = report(reg, episodes, [])["splits"]["test"]
    assert split["non_overlapping_time_groups"] == 2
    assert split["statistical_independence"] == "not_established"


def test_decimal_precision_unknown_validation_future_result_and_clock():
    reg = opportunity_registration(
        allocation_policy=dict(cap_percent="19.123456789012345678901234567890123456789")
    )
    ep = episode(reg)
    with localcontext() as context:
        context.prec = 416
        tier = reg.protocol.allocation_policy.cap_percent / Decimal(2)
    row = outcome(
        reg,
        ep,
        recommended_percent=tier,
        net_return_percent="0.123456789012345678901234567890123456789",
    )
    assert row.recommended_percent == tier
    assert report(reg, [ep], [row])["splits"]["test"]["arms"]["price_breakout"][
        "known_mean_net_return_percent"
    ] == str(row.net_return_percent)
    for changes in (
        dict(status="coverage_gap", net_return_percent="0"),
        dict(net_return_percent=0.1),
        dict(recommended_percent="7"),
        dict(simulation_version="aggregate-strategy-simulation-v1"),
    ):
        with pytest.raises(ValidationError):
            outcome(reg, ep, **changes)
    with pytest.raises(ValueError, match="result_not_known"):
        report(
            opportunity_registration("prospective_pit"),
            [ep],
            [outcome(opportunity_registration(), ep)],
            at=BASE + timedelta(days=43),
        )
