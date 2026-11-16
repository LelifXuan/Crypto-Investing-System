"""Descriptive matched returns; missing cells never acquire zero returns."""

from collections import Counter
from decimal import Decimal, localcontext

from app.schemas.research import ResearchHistory
from app.schemas.research_diagnostic import DiagnosticBatch, DiagnosticProtocol, DiagnosticReport
from app.schemas.research_momentum import _epoch_ms
from app.services.research_strategy_levels import _digest

FAMILIES = ("price_breakout", "compression_breakout", "left_trial")
KNOWN = {"completed", "no_trade", "filtered"}
ZERO = Decimal(0)


def _mean_bounds(totals, count, fields):
    return tuple(totals[name] / count for name in fields) if count else None


class _Cohort:
    def __init__(self):
        self.received = 0
        self.counts = {family: Counter() for family in FAMILIES}
        self.sums = {family: ZERO for family in FAMILIES}
        self.wins = Counter()
        self.entries = Counter()
        self.excursion_counts = {family: Counter() for family in FAMILIES}
        self.excursion_totals = {family: Counter() for family in FAMILIES}
        self.delta, self.pairs = Counter(), Counter()
        self.outcomes, self.outcome_totals, self.locations = 0, Counter(), Counter()

    def add(self, candidate):
        self.received += 1
        outcome = candidate.price_outcome
        if outcome is not None and outcome.status == "complete":
            self.outcomes += 1
            for name in (
                "high_low_range_over_frozen_atr",
                "maximum_absolute_close_change_over_frozen_atr",
                "longest_upper_close_run",
                "longest_lower_close_run",
            ):
                self.outcome_totals[name] += getattr(outcome, name)
            self.locations[outcome.terminal_close_location] += 1
        arms = {value.family: value for value in candidate.arms}
        for family, arm in arms.items():
            self.counts[family][arm.status] += 1
            self.entries[family] += sum(value.kind == "entry" for value in arm.events)
            if arm.status in KNOWN:
                if arm.net_return_percent is None or (
                    arm.status != "completed" and arm.net_return_percent != 0
                ):
                    raise ValueError("diagnostic_known_status_has_invalid_net_return")
                self.sums[family] += arm.net_return_percent
                self.wins[family] += arm.status == "completed" and arm.net_return_percent > 0
            for excursion in arm.excursions:
                self.excursion_counts[family][excursion.status] += 1
                if excursion.status == "bounded":
                    for name in (
                        "adverse_return_lower_percent",
                        "adverse_return_upper_percent",
                        "favorable_return_lower_percent",
                        "favorable_return_upper_percent",
                    ):
                        self.excursion_totals[family][name] += getattr(excursion, name)
        for family in FAMILIES[1:]:
            first, other = arms[FAMILIES[0]], arms[family]
            if first.status in KNOWN and other.status in KNOWN:
                self.pairs[family] += 1
                self.delta[family] += other.net_return_percent - first.net_return_percent

    def report(self, expected, *, primary):
        arms = {}
        for family in FAMILIES:
            counts = self.counts[family]
            known = sum(counts[state] for state in KNOWN)
            excursion_counts = self.excursion_counts[family]

            arms[family] = dict(
                opportunities=expected,
                known=known,
                unknown=expected - known,
                trades=counts["completed"],
                winning_trades=self.wins[family],
                entry_attempts=self.entries[family],
                status_counts=dict(counts) | {"missing_candidate": expected - self.received},
                known_mean_net_return_percent=self.sums[family] / known if known else None,
                all_opportunity_mean_net_return_percent=self.sums[family] / expected
                if expected and known == expected
                else None,
                excursion_attempts=sum(excursion_counts.values()),
                unavailable_excursion_attempts=excursion_counts["unavailable"],
                known_mean_adverse_bounds_percent=_mean_bounds(
                    self.excursion_totals[family],
                    excursion_counts["bounded"],
                    ("adverse_return_lower_percent", "adverse_return_upper_percent"),
                ),
                known_mean_favorable_bounds_percent=_mean_bounds(
                    self.excursion_totals[family],
                    excursion_counts["bounded"],
                    ("favorable_return_lower_percent", "favorable_return_upper_percent"),
                ),
            )
        comparisons = {
            family: dict(
                complete_pairs=self.pairs[family],
                unknown_pairs=expected - self.pairs[family],
                known_mean_delta_percentage_points=self.delta[family] / self.pairs[family]
                if self.pairs[family]
                else None,
                all_opportunity_mean_delta_percentage_points=self.delta[family] / expected
                if expected and self.pairs[family] == expected
                else None,
            )
            for family in FAMILIES[1:]
        }
        return dict(
            expected_candidates=expected,
            received_candidates=self.received,
            price_outcomes=dict(
                known=self.outcomes,
                unknown=expected - self.outcomes,
                terminal_close_location_counts=dict(self.locations),
                **{
                    "known_mean_" + name: Decimal(self.outcome_totals[name]) / self.outcomes
                    if self.outcomes
                    else None
                    for name in (
                        "high_low_range_over_frozen_atr",
                        "maximum_absolute_close_change_over_frozen_atr",
                        "longest_upper_close_run",
                        "longest_lower_close_run",
                    )
                },
            ),
            arms=arms,
            comparisons=comparisons,
            dependence="independence_not_established" if primary else "overlapping_not_independent",
        )


def diagnostic_metrics(protocol, batches, *, dataset_hash, evaluated_at):
    protocol = DiagnosticProtocol.model_validate(protocol)
    at = ResearchHistory.aware_utc(evaluated_at)
    if protocol.test.end > at:
        raise ValueError("diagnostic_windows_must_be_historical")
    with localcontext() as context:
        context.prec = 416
        return _metrics(protocol, batches, dataset_hash, at)


def _metrics(protocol, batches, dataset_hash, at):
    digest = _digest(protocol)
    segments, expected, selected, purged, intervals = [], Counter(), Counter(), Counter(), {}
    cohorts = {name: (_Cohort(), _Cohort()) for name in ("development", "validation", "test")}
    offset = 0
    for series in protocol.universe:
        duration = series.duration_ms
        for name in cohorts:
            window = getattr(protocol, name)
            start, end = _epoch_ms(window.start), _epoch_ms(window.end)
            count = (end - start) // duration
            segments.append((offset, offset + count, series, name, start, end))
            anchor = start + protocol.embargo_bars * duration
            for stamp in range(start, end, duration):
                if stamp < anchor or stamp + protocol.maximum_outcome_bars * duration > end:
                    purged[name] += 1
                else:
                    expected[name] += 1
                    if (stamp - anchor) // duration % protocol.maximum_outcome_bars == 0:
                        selected[name] += 1
                        intervals.setdefault(name, []).append(
                            (stamp, stamp + protocol.maximum_outcome_bars * duration)
                        )
            offset += count
    seen, received = set(), Counter()
    for raw in batches:
        batch = DiagnosticBatch.model_validate(raw)
        if (
            batch.protocol_hash,
            batch.dataset_hash,
            batch.evaluated_at,
            batch.total_candidates,
        ) != (
            digest,
            dataset_hash,
            at,
            offset,
        ):
            raise ValueError("diagnostic_batch_report_identity_mismatch")
        for row in batch.candidates:
            if row.offset in seen:
                raise ValueError("diagnostic_candidate_received_twice")
            segment = next((s for s in segments if s[0] <= row.offset < s[1]), None)
            if segment is None:
                raise ValueError("diagnostic_candidate_outside_registered_grid")
            begin, _, series, name, start, end = segment
            stamp = start + (row.offset - begin) * series.duration_ms
            horizon = stamp + protocol.maximum_outcome_bars * series.duration_ms
            anchor = start + protocol.embargo_bars * series.duration_ms
            selection = (
                "purged"
                if stamp < anchor or horizon > end
                else "selected"
                if ((stamp - anchor) // series.duration_ms % protocol.maximum_outcome_bars == 0)
                else "overlapping"
            )
            if (
                row.series,
                row.split,
                _epoch_ms(row.decision_at),
                _epoch_ms(row.outcome_horizon_at),
                row.primary_selection,
            ) != (
                series,
                name,
                stamp,
                horizon,
                selection,
            ):
                raise ValueError("diagnostic_candidate_grid_identity_mismatch")
            seen.add(row.offset)
            received[name] += 1
            if row.price_outcome is not None and (
                row.formation is None
                or row.price_outcome.expected_bars != protocol.maximum_outcome_bars
            ):
                raise ValueError("diagnostic_observation_candidate_horizon_invalid")
            if selection == "purged":
                if (
                    any(
                        arm.status != "purged" or arm.net_return_percent is not None
                        for arm in row.arms
                    )
                    or row.price_outcome is not None
                ):
                    raise ValueError("diagnostic_purged_cell_cannot_publish_returns")
                continue
            cohorts[name][0].add(row)
            if selection == "selected":
                cohorts[name][1].add(row)
    splits = {}
    for name, (all_rows, primary) in cohorts.items():
        groups = []
        for start, end in sorted(intervals.get(name, [])):
            if groups and start < groups[-1]:
                groups[-1] = max(groups[-1], end)
            else:
                groups.append(end)
        all_report = all_rows.report(expected[name], primary=False)
        primary_report = primary.report(selected[name], primary=True)
        total = expected[name] + purged[name]
        unknown = any(value["unknown"] for value in all_report["arms"].values())
        trades = any(value["trades"] for value in primary_report["arms"].values())
        splits[name] = dict(
            grid_candidates=total,
            received_candidates=received[name],
            missing_candidates=total - received[name],
            purged_candidates=purged[name],
            primary_time_groups=len(groups),
            status="inventory_incomplete"
            if received[name] < total
            else "coverage_incomplete"
            if unknown
            else "insufficient_sample"
            if len(groups) < protocol.minimum_time_groups
            else "insufficient_trades"
            if not trades
            else "descriptive_only",
            all_nonpurged=all_report,
            primary_subsample=primary_report,
        )
    return DiagnosticReport(
        protocol_hash=digest,
        dataset_hash=dataset_hash,
        evaluated_at=at,
        grid_candidates=offset,
        received_candidates=len(seen),
        splits=splits,
    )
