"""Staged normalized-return kernel; registry/cohort inventory is NOT yet trusted.

Allocation tiers are disclosed separately. Multiplying unlevered return by a
margin fraction would silently assume user leverage and is prohibited here.
"""

from datetime import timedelta
from decimal import Decimal, localcontext

from app.schemas.research import ResearchHistory
from app.schemas.research_opportunity_experiment import (
    OpportunityExperimentEpisode,
    OpportunityExperimentOutcome,
    OpportunityExperimentRegistration,
)
from app.schemas.research_strategy import strategy_payload_hash

FAMILIES = ("price_breakout", "compression_breakout", "left_trial")
STATUSES = (
    "completed",
    "no_trade",
    "open",
    "waiting",
    "source_unavailable",
    "ambiguous",
    "coverage_gap",
    "unexecutable",
)


def opportunity_experiment_metrics(registration, episodes, rows, *, as_of):
    registration = OpportunityExperimentRegistration.model_validate(registration)
    episodes = tuple(OpportunityExperimentEpisode.model_validate(v) for v in episodes)
    rows = tuple(OpportunityExperimentOutcome.model_validate(v) for v in rows)
    at = ResearchHistory.aware_utc(as_of)
    protocol = registration.protocol
    if at < registration.recorded_at:
        raise ValueError("opportunity_experiment_registration_not_known")
    allowed = {s.key for s in protocol.universe}
    cells = {}
    for episode in episodes:
        if episode.episode_id in cells:
            raise ValueError("opportunity_experiment_duplicate_episode_inventory")
        if episode.series.key not in allowed:
            raise ValueError("opportunity_experiment_market_not_registered")
        if max(episode.decision_at, episode.inputs_known_at) > at:
            raise ValueError("opportunity_experiment_input_not_known")
        if protocol.cohort == "prospective_pit" and (
            episode.inputs_known_at > episode.decision_at
            or episode.decision_at < registration.recorded_at
        ):
            raise ValueError("opportunity_experiment_late_archive_is_not_prospective_pit")
        end = episode.decision_at + timedelta(
            milliseconds=episode.series.duration_ms * protocol.maximum_outcome_bars
        )
        cells[episode.episode_id] = dict(episode=episode, end=end, arms={})
    arms = {a.parameters.family: a for a in protocol.arms}
    cost_hash = strategy_payload_hash(protocol.costs)
    for row in rows:
        cell = cells.get(row.episode_id)
        if cell is None:
            raise ValueError("opportunity_experiment_outcome_not_in_episode_inventory")
        episode = cell["episode"]
        if any(
            getattr(row, key) != getattr(episode, key)
            for key in ("series", "price_snapshot_id", "decision_at", "inputs_known_at")
        ):
            raise ValueError("opportunity_experiment_paired_episode_inputs_mismatch")
        if row.arm in cell["arms"]:
            raise ValueError("opportunity_experiment_duplicate_episode_arm")
        if (
            row.parameters_hash != strategy_payload_hash(arms[row.arm].parameters)
            or row.filters_hash != strategy_payload_hash(arms[row.arm].filters)
            or row.costs_hash != cost_hash
            or row.allocation_policy != protocol.allocation_policy
            or row.direction != protocol.direction
        ):
            raise ValueError("opportunity_experiment_registered_terms_mismatch")
        if row.outcome_known_at > at:
            raise ValueError("opportunity_experiment_result_not_known")
        if row.outcome_end_at is not None and row.outcome_end_at > cell["end"]:
            raise ValueError("opportunity_experiment_outcome_exceeds_registered_horizon")
        cell["arms"][row.arm] = row
    splits = {}
    with localcontext() as context:
        context.prec = 416
        for name in ("development", "validation", "test"):
            window = getattr(protocol, name)
            eligible, purged = [], 0
            for cell in cells.values():
                episode = cell["episode"]
                if not window.start <= episode.decision_at < window.end:
                    continue
                embargo = timedelta(milliseconds=protocol.embargo_bars * episode.series.duration_ms)
                # A known short exit cannot earn inclusion near a split boundary.
                if episode.decision_at < window.start + embargo or cell["end"] > window.end:
                    purged += 1
                else:
                    eligible.append(cell)
            groups = []
            for cell in sorted(eligible, key=lambda c: c["episode"].decision_at):
                if groups and cell["episode"].decision_at <= groups[-1]:
                    groups[-1] = max(groups[-1], cell["end"])
                else:
                    groups.append(cell["end"])
            report_arms = {}
            for family in FAMILIES:
                values = [cell["arms"].get(family) for cell in eligible]
                known = [
                    r for r in values if r is not None and r.status in {"completed", "no_trade"}
                ]
                trades = [r for r in known if r.status == "completed"]
                net = sum((r.net_return_percent for r in known), Decimal(0))
                report_arms[family] = dict(
                    opportunities=len(values),
                    known=len(known),
                    unknown=len(values) - len(known),
                    trades=len(trades),
                    no_trade=len(known) - len(trades),
                    winning_trades=sum(r.net_return_percent > 0 for r in trades),
                    outcome_status_counts={
                        s: sum(r is not None and r.status == s for r in values) for s in STATUSES
                    }
                    | {"missing_arm": sum(r is None for r in values)},
                    # Arithmetic average of opportunity returns, not a portfolio equity curve.
                    known_mean_net_return_percent=str(net / len(known)) if known else None,
                    all_opportunity_mean_net_return_percent=str(net / len(values))
                    if values and len(known) == len(values)
                    else None,
                )
            comparisons = {}
            for family in FAMILIES[1:]:
                pairs = []
                for cell in eligible:
                    baseline, candidate = cell["arms"].get(FAMILIES[0]), cell["arms"].get(family)
                    if (
                        baseline is not None
                        and candidate is not None
                        and baseline.status in {"completed", "no_trade"}
                        and candidate.status in {"completed", "no_trade"}
                    ):
                        pairs.append(candidate.net_return_percent - baseline.net_return_percent)
                comparisons[family] = dict(
                    complete_pairs=len(pairs),
                    unknown_pairs=len(eligible) - len(pairs),
                    mean_delta_on_complete_pairs_percentage_points=str(
                        sum(pairs, Decimal(0)) / len(pairs)
                    )
                    if pairs
                    else None,
                    all_opportunity_mean_delta_percentage_points=str(
                        sum(pairs, Decimal(0)) / len(eligible)
                    )
                    if eligible and len(pairs) == len(eligible)
                    else None,
                )
            splits[name] = dict(
                episodes=len(eligible),
                purged_by_registered_clock=purged,
                non_overlapping_time_groups=len(groups),
                statistical_independence="not_established",
                status="incomplete_window"
                if at < window.end
                else "insufficient_sample"
                if len(groups) < protocol.minimum_time_groups
                else "coverage_incomplete"
                if any(a["unknown"] for a in report_arms.values())
                else "descriptive_only",
                arms=report_arms,
                paired_comparisons=comparisons,
            )
    return dict(
        version="opportunity-experiment-descriptive-metrics-v1",
        cohort=protocol.cohort,
        as_of=at.isoformat(),
        registered_at=registration.recorded_at.isoformat(),
        splits=splits,
        return_unit="percent_of_total_modeled_entry_notional_without_leverage",
        weighting="each_opportunity_equal_not_allocation_weighted",
        allocation_policy=protocol.allocation_policy.model_dump(mode="json"),
        costs=protocol.costs.model_dump(mode="json"),
        simulation_version="liquid-aggregate-strategy-simulation-v1",
        probability_evaluation="not_calibrated",
        actual_pnl_evaluation="not_evaluated",
        portfolio_pnl_evaluation="not_evaluated",
        allocation_effect="not_evaluated_user_leverage_unknown",
        compression_comparison="compression_and_confirmation_joint_condition",
        authority="none",
        cohort_inventory="caller_supplied_requires_immutable_trusted_registry",
        parameter_search_audit="requires_account_free_immutable_registry_adapter",
    )
