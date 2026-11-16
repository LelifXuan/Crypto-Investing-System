"""Exact source-event budgets, not wallet projection or account PnL.

The source cash event is counted once. Components and allocations are only
explanations of that event; they NEVER increase its monetary movement. Netted
profit/loss can have gross magnitudes larger than the net event, but only with
an explicit complete component set. Each component has its own signed budget.
"""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from app.domain.execution.contracts import identity, utc
from app.domain.execution.positions import ExactAmount
from app.schemas.execution_basis import PositionOpeningInput, StoredBasis
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_import import StoredFill, canonical
from app.schemas.execution_settlement import SettlementSelectionInput

VERSION = "settlement-source-budget-v1-candidate"


@dataclass(frozen=True)
class NativeTotal:
    currency: str
    value: ExactAmount


@dataclass(frozen=True)
class PurposeTotal:
    currency: str
    purpose: str
    value: ExactAmount


@dataclass(frozen=True)
class EventBudget:
    cash_fact_id: str
    currency: str | None
    selected_source_delta: ExactAmount | None
    component_net: ExactAmount | None
    allocated_net: ExactAmount | None
    unallocated_net: ExactAmount | None
    unallocated_gross: ExactAmount | None
    allocations: tuple[str, ...]
    selected_amounts_reconciled: bool
    issues: tuple[str, ...]


@dataclass(frozen=True)
class SettlementReconciliation:
    formula_version: str
    selection_id: str
    account_id: str
    period_start: datetime
    period_end: datetime
    known_as_of: datetime
    selection_accepted_at: datetime
    selection_recorded_by: str
    events: tuple[EventBudget, ...]
    selected_settlement_deltas: tuple[NativeTotal, ...]
    known_allocated_by_purpose: tuple[PurposeTotal, ...]
    selected_amounts_reconciled: bool
    issues: tuple[str, ...]
    source_validation: str = "importer_asserted"
    selection_only: bool = True
    required_next_checks: tuple[str, ...] = (
        "coverage",
        "source_overlap",
        "position_replay",
        "settlement_economic_match",
        "inventory_fee_disposal",
        "wallet_semantics",
        "fx",
        "marks",
    )


def reconcile_settlements(
    selection, *, accepted_at, recorded_by, known_as_of, cash_events=(), fills=(), positions=()
):
    if not isinstance(selection, SettlementSelectionInput):
        raise ValueError("settlement_selection_dto_required")
    selection = SettlementSelectionInput.model_validate(
        canonical(selection.model_dump(warnings=False))
    )
    for clock in (accepted_at, known_as_of):
        utc(clock)
    identity(recorded_by)
    if selection.through_inclusive > accepted_at:
        raise ValueError("settlement_period_after_acceptance")
    cash_events, fills, positions = tuple(cash_events), tuple(fills), tuple(positions)
    if max(len(cash_events), len(fills)) > 100000 or len(positions) > 1000:
        raise ValueError("settlement_input_budget_exceeded")
    if any(
        not isinstance(row, StoredCashEvent) or row.event.kind != "SETTLEMENT"
        for row in cash_events
    ):
        raise ValueError("settlement_cash_kind_required")
    if any(not isinstance(row, StoredFill) for row in fills):
        raise ValueError("settlement_stored_fill_required")
    if any(
        not isinstance(row, StoredBasis) or not isinstance(row.fact, PositionOpeningInput)
        for row in positions
    ):
        raise ValueError("settlement_position_basis_required")
    if (
        any(row.event.account_id != selection.account_id for row in cash_events)
        or any(row.fill.account_id != selection.account_id for row in fills)
        or any(row.fact.account_id != selection.account_id for row in positions)
    ):
        raise ValueError("settlement_account_mismatch")
    for rows in (cash_events, fills, positions):
        if len({row.fact_id for row in rows}) != len(rows):
            raise ValueError("settlement_duplicate_fact_selection")
    economic_cash = [
        (row.event.source, row.event.account_id, row.event.event_id) for row in cash_events
    ]
    economic_fills = [(row.fill.source, row.fill.account_id, row.fill.fill_id) for row in fills]
    if len(set(economic_cash)) != len(economic_cash) or len(set(economic_fills)) != len(fills):
        raise ValueError("settlement_duplicate_economic_identity")
    cash_by_id = {row.fact_id: row for row in cash_events}
    visible_fills = {row.fact_id: row for row in fills if row.known_at <= known_as_of}
    terms = {}
    for specification in (
        *(row.specification for row in visible_fills.values()),
        *(row.fact.specification for row in positions if row.known_at <= known_as_of),
    ):
        old = terms.get(specification.spec_id)
        if old is not None and old != specification:
            raise ValueError("settlement_specification_conflict")
        terms[specification.spec_id] = specification
    groups = {group.cash_fact_id: group for group in selection.groups}
    event_results, issues, source_totals, purpose_totals = [], set(), {}, {}
    spot_budgets, spot_assigned, referenced_spot_fills = {}, {}, set()
    sources_by_currency = {}
    for fact_id in sorted(set(cash_by_id) | set(groups)):
        row, group = cash_by_id.get(fact_id), groups.get(fact_id)
        problems = set()
        if row is None:
            problems.add("settlement_cash_fact_missing")
        elif row.known_at > known_as_of or not (
            selection.from_exclusive < row.event.effective_at <= selection.through_inclusive
        ):
            problems.add("settlement_cash_not_visible")
        if problems:
            event_results.append(
                EventBudget(
                    fact_id, None, None, None, None, None, None, (), False, tuple(sorted(problems))
                )
            )
            issues.update(f"{problem}:{fact_id}" for problem in problems)
            continue
        currency, source_delta = row.event.currency, Fraction(row.event.wallet_delta)
        sources_by_currency.setdefault(currency, set()).add(row.event.source)
        source_totals[currency] = source_totals.get(currency, Fraction(0)) + source_delta
        if group is None:
            problems.add("settlement_classification_missing")
        if accepted_at > known_as_of:
            problems.add("settlement_selection_not_yet_known")
        if group is None or accepted_at > known_as_of:
            event_results.append(
                EventBudget(
                    fact_id,
                    currency,
                    ExactAmount.of(source_delta),
                    None,
                    None,
                    None,
                    None,
                    (),
                    False,
                    tuple(sorted(problems)),
                )
            )
            issues.update(f"{problem}:{fact_id}" for problem in problems)
            continue
        units = (
            {None: source_delta}
            if group.mode == "ATOMIC"
            else {item.component_id: Fraction(item.wallet_delta) for item in group.components}
        )
        component_net = sum(units.values(), Fraction(0))
        if not group.components_complete:
            problems.add("settlement_component_set_incomplete")
        if group.components_complete and component_net != source_delta:
            raise ValueError("settlement_component_net_mismatch")
        assigned = {unit: Fraction(0) for unit in units}
        allocation_counts = {unit: 0 for unit in units}
        valid_purposes = {}
        for allocation in group.allocations:
            unit, amount = allocation.component_id, Fraction(allocation.wallet_delta)
            budget = units[unit]
            if amount and (not budget or (amount > 0) != (budget > 0)):
                raise ValueError("settlement_allocation_sign_mismatch")
            assigned[unit] += amount
            allocation_counts[unit] += 1
            if abs(assigned[unit]) > abs(budget):
                raise ValueError("settlement_allocation_budget_exceeded")
            if allocation.purpose == "OTHER":
                problems.add("settlement_purpose_unresolved")
            elif allocation.spec_id is not None:
                spec = terms.get(allocation.spec_id)
                if spec is None:
                    problems.add("settlement_spec_not_visible:" + allocation.spec_id)
                else:
                    expected_currency = (
                        spec.base_currency
                        if allocation.purpose == "SPOT_BASE_PRINCIPAL"
                        else spec.quote_currency
                        if allocation.purpose == "SPOT_QUOTE_PRINCIPAL"
                        else spec.settlement_currency
                    )
                    spot = allocation.purpose.startswith("SPOT_")
                    fee_or_funding = allocation.purpose in {"FEE_COMPONENT", "FUNDING_COMPONENT"}
                    if not fee_or_funding and (
                        (spec.payoff == "SPOT") != spot or expected_currency != currency
                    ):
                        raise ValueError("settlement_payoff_or_currency_mismatch")
                    if (
                        row.event.instrument_id is not None
                        and row.event.instrument_id != spec.instrument_id
                    ):
                        raise ValueError("settlement_instrument_mismatch")
                if row.event.fill_fact_id is not None and set(allocation.fill_fact_ids) != {
                    row.event.fill_fact_id
                }:
                    raise ValueError("settlement_cash_fill_link_mismatch")
                for fill_id in allocation.fill_fact_ids:
                    fill = visible_fills.get(fill_id)
                    if fill is None:
                        problems.add("settlement_fill_not_visible:" + fill_id)
                    elif fill.specification.spec_id != allocation.spec_id:
                        raise ValueError("settlement_fill_spec_mismatch")
                    elif fill.fill.executed_at > row.event.effective_at:
                        raise ValueError("settlement_fill_after_cash_event")
                    elif allocation.purpose.startswith("SPOT_"):
                        # Principal is independently bounded by the selected
                        # canonical fill, not merely by a user-supplied component.
                        key = fill_id, allocation.purpose
                        quantity = Fraction(fill.fill.signed_quantity) * Fraction(
                            fill.specification.multiplier
                        )
                        expected = (
                            quantity
                            if allocation.purpose == "SPOT_BASE_PRINCIPAL"
                            else -quantity * Fraction(fill.fill.price)
                        )
                        if amount and (amount > 0) != (expected > 0):
                            raise ValueError("settlement_spot_principal_sign_mismatch")
                        spot_budgets[key] = expected
                        spot_assigned[key] = spot_assigned.get(key, Fraction(0)) + amount
                        if abs(spot_assigned[key]) > abs(expected):
                            raise ValueError("settlement_spot_principal_exceeds_fill")
                        referenced_spot_fills.add(fill_id)
            valid_purposes[allocation.purpose] = (
                valid_purposes.get(allocation.purpose, Fraction(0)) + amount
            )
        remaining = {unit: budget - assigned[unit] for unit, budget in units.items()}
        if any(remaining.values()) or any(not count for count in allocation_counts.values()):
            problems.add("settlement_allocation_incomplete")
        allocated_net = sum(assigned.values(), Fraction(0))
        # Incomplete source components or invisible references cannot supply
        # attributed money to a downstream report. Never substitute zero.
        attribution_unknown = any(
            problem.startswith(
                (
                    "settlement_component_set_incomplete",
                    "settlement_spec_not_visible",
                    "settlement_fill_not_visible",
                )
            )
            for problem in problems
        )
        if not attribution_unknown:
            for purpose, amount in valid_purposes.items():
                key = currency, purpose
                purpose_totals[key] = purpose_totals.get(key, Fraction(0)) + amount
        event_results.append(
            EventBudget(
                fact_id,
                currency,
                ExactAmount.of(source_delta),
                ExactAmount.of(component_net),
                None if attribution_unknown else ExactAmount.of(allocated_net),
                None if attribution_unknown else ExactAmount.of(source_delta - allocated_net),
                None
                if attribution_unknown
                else ExactAmount.of(sum(map(abs, remaining.values()), Fraction(0))),
                tuple(item.allocation_id for item in group.allocations),
                not problems,
                tuple(sorted(problems)),
            )
        )
        issues.update(f"{problem}:{fact_id}" for problem in problems)
    for key, expected in spot_budgets.items():
        if spot_assigned[key] != expected:
            issues.add(f"settlement_spot_principal_incomplete:{key[0]}:{key[1]}")
    for fill_id in referenced_spot_fills:
        if any(
            (fill_id, purpose) not in spot_budgets
            for purpose in ("SPOT_BASE_PRINCIPAL", "SPOT_QUOTE_PRINCIPAL")
        ):
            issues.add("settlement_spot_principal_other_leg_missing:" + fill_id)
    for currency, sources in sources_by_currency.items():
        if len(sources) > 1:
            issues.add("settlement_source_overlap_unresolved:" + currency)
    return SettlementReconciliation(
        VERSION,
        selection.selection_id,
        selection.account_id,
        selection.from_exclusive,
        selection.through_inclusive,
        known_as_of,
        accepted_at,
        recorded_by,
        tuple(event_results),
        tuple(NativeTotal(c, ExactAmount.of(v)) for c, v in sorted(source_totals.items())),
        tuple(
            PurposeTotal(c, p, ExactAmount.of(v)) for (c, p), v in sorted(purpose_totals.items())
        ),
        not issues,
        tuple(sorted(issues)),
    )
