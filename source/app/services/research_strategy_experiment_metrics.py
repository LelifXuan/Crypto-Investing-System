"""Staged descriptive kernel; trusted archive adapters/registry are still required."""

from datetime import timedelta
from decimal import Decimal, localcontext

from app.schemas.research import ResearchHistory
from app.schemas.research_strategy import strategy_payload_hash
from app.schemas.research_strategy_aggregate import StrategyAggregateCost

FAMILIES = ("price_breakout", "compression_breakout", "left_trial")


def experiment_metrics(registration, rows, *, as_of):
    as_of = ResearchHistory.aware_utc(as_of)
    protocol = registration.protocol
    if protocol.version != "research-experiment-protocol-v1":
        raise ValueError("opportunity_experiment_requires_episode_inventory_and_normalized_kernel")
    if as_of < registration.recorded_at:
        raise ValueError("experiment_registration_not_known")
    windows = {name: getattr(protocol, name) for name in ("development", "validation", "test")}
    allowed = {value.key for value in protocol.universe}
    arm_hashes = {
        arm.parameters.family: strategy_payload_hash(arm.parameters) for arm in protocol.arms
    }
    filter_hashes = {
        arm.parameters.family: strategy_payload_hash(arm.filters) for arm in protocol.arms
    }
    costs_hash = strategy_payload_hash(protocol.costs)
    simulation_version = (
        "aggregate-strategy-simulation-v1"
        if isinstance(protocol.costs, StrategyAggregateCost)
        else "strategy-execution-simulation-v1"
    )
    episodes = {}
    for row in rows:
        if (
            row.parameters_hash != arm_hashes[row.arm]
            or row.filters_hash != filter_hashes[row.arm]
            or row.costs_hash != costs_hash
            or row.common_risk_budget_usdt != protocol.common_risk_budget_usdt
            or row.direction != protocol.direction
            or row.simulation_version != simulation_version
        ):
            raise ValueError("experiment_registered_parameters_costs_or_risk_mismatch")
        if row.series.key not in allowed:
            raise ValueError("experiment_market_not_registered")
        if row.outcome_known_at > as_of or row.inputs_known_at > as_of or row.decision_at > as_of:
            raise ValueError("experiment_input_or_result_not_known")
        if protocol.cohort == "prospective_pit" and (
            row.inputs_known_at > row.decision_at or row.decision_at < registration.recorded_at
        ):
            raise ValueError("experiment_late_archive_is_not_prospective_pit")
        end = row.decision_at + timedelta(
            milliseconds=row.series.duration_ms * protocol.maximum_outcome_bars
        )
        if row.outcome_end_at is not None and row.outcome_end_at > end:
            raise ValueError("experiment_outcome_exceeds_registered_horizon")
        episode = episodes.setdefault(
            row.episode_id,
            dict(
                series=row.series.key,
                root=row.price_snapshot_id,
                decision=row.decision_at,
                end=end,
                rows={},
            ),
        )
        if (episode["series"], episode["root"], episode["decision"]) != (
            row.series.key,
            row.price_snapshot_id,
            row.decision_at,
        ):
            raise ValueError("experiment_paired_episode_inputs_mismatch")
        if row.arm in episode["rows"]:
            raise ValueError("experiment_duplicate_episode_arm")
        episode["rows"][row.arm] = row
    output = {}
    for name, window in windows.items():
        eligible = []
        purged = 0
        for value in episodes.values():
            if not window.start <= value["decision"] < window.end:
                continue
            series = next(s for s in protocol.universe if s.key == value["series"])
            embargo = timedelta(milliseconds=protocol.embargo_bars * series.duration_ms)
            # Purge from the registered maximum horizon, never the realized
            # duration; selecting short winning exits here would leak outcomes.
            if value["decision"] < window.start + embargo or value["end"] > window.end:
                purged += 1
            else:
                eligible.append(value)
        groups = []
        for value in sorted(eligible, key=lambda item: item["decision"]):
            if groups and value["decision"] <= groups[-1]["end"]:
                groups[-1]["end"] = max(groups[-1]["end"], value["end"])
            else:
                groups.append(dict(end=value["end"]))
        arms = {}
        with localcontext() as context:
            context.prec = 416
            for family in FAMILIES:
                cells = [episode["rows"].get(family) for episode in eligible]
                known = [
                    row
                    for row in cells
                    if row is not None and row.status in {"completed", "no_trade"}
                ]
                trades = [row for row in known if row.status == "completed"]
                net = sum((row.net_pnl_scenario for row in known), Decimal(0))
                unknown = len(cells) - len(known)
                arms[family] = dict(
                    opportunities=len(cells),
                    known=len(known),
                    unknown=unknown,
                    trades=len(trades),
                    no_trade=sum(row.status == "no_trade" for row in known),
                    outcome_status_counts={
                        status: sum(row is not None and row.status == status for row in cells)
                        for status in (
                            "completed",
                            "no_trade",
                            "open",
                            "waiting",
                            "source_unavailable",
                            "ambiguous",
                            "coverage_gap",
                            "unexecutable",
                        )
                    }
                    | {"missing_arm": sum(row is None for row in cells)},
                    winning_trades=sum(row.net_pnl_scenario > 0 for row in trades),
                    known_net_sum=str(net) if known else None,
                    all_opportunity_net=str(net) if cells and not unknown else None,
                    mean_net_per_common_risk=str(
                        net / (len(cells) * protocol.common_risk_budget_usdt)
                    )
                    if cells and not unknown
                    else None,
                )
            comparisons = {}
            for family in FAMILIES[1:]:
                pairs = []
                for episode in eligible:
                    baseline = episode["rows"].get("price_breakout")
                    other = episode["rows"].get(family)
                    if (
                        baseline is not None
                        and other is not None
                        and baseline.status in {"completed", "no_trade"}
                        and other.status in {"completed", "no_trade"}
                    ):
                        pairs.append(other.net_pnl_scenario - baseline.net_pnl_scenario)
                delta = sum(pairs, Decimal(0))
                comparisons[family] = dict(
                    complete_pairs=len(pairs),
                    unknown_pairs=len(eligible) - len(pairs),
                    net_delta_on_complete_pairs=str(delta) if pairs else None,
                    mean_delta_per_common_risk=str(
                        delta / (len(pairs) * protocol.common_risk_budget_usdt)
                    )
                    if pairs
                    else None,
                )
        output[name] = dict(
            episodes=len(eligible),
            purged_by_registered_clock=purged,
            non_overlapping_time_groups=len(groups),
            statistical_independence="not_established",
            status="incomplete_window"
            if as_of < window.end
            else "insufficient_sample"
            if len(groups) < protocol.minimum_time_groups
            else "descriptive_only",
            arms=arms,
            paired_comparisons=comparisons,
        )
    return dict(
        version="experiment-descriptive-metrics-v1",
        cohort=protocol.cohort,
        as_of=as_of.isoformat(),
        registered_at=registration.recorded_at.isoformat(),
        splits=output,
        probability_evaluation="not_calibrated",
        actual_pnl_evaluation="not_evaluated",
        compression_comparison="compression_and_confirmation_joint_condition",
        authority="none",
        portfolio_pnl_evaluation="not_evaluated",
        costs=protocol.costs.model_dump(mode="json"),
        simulation_version=simulation_version,
        parameter_search_audit="requires_immutable_registry_not_yet_implemented",
    )
