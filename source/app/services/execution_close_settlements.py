"""Match actual source-budgeted payments with independently replayed close amounts.

The source convention determines economic profit; accounting FIFO/AVG_COST is
not a caller switch here. Opening claims remain separate from new-close pools.
No cash events, equity, complete-history assertion or report are created.
"""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from app.domain.execution.positions import ExactAmount
from app.schemas.execution_derived_values import VERSION as RATIO_WIRE_VERSION
from app.schemas.execution_derived_values import result_values
from app.schemas.execution_import import body_hash
from app.services.execution_close_claims import EconomicCloseClaims, derive_economic_close_claims
from app.services.execution_opening_claims import (
    OpeningClaimsReconciliation,
    reconcile_opening_claims,
)

VERSION = "source-economic-close-settlement-match-v2"


@dataclass(frozen=True)
class EconomicClosePool:
    spec_id: str
    currency: str
    close_fact_ids: tuple[str, ...]
    allocation_keys: tuple[tuple[str, str, str], ...]
    expected_economic: ExactAmount | None
    selected_settlement: ExactAmount
    remaining_selected_close_amount: ExactAmount | None
    valid: bool
    issues: tuple[str, ...]


@dataclass(frozen=True)
class SourceCloseSettlementMatch:
    formula_version: str
    account_id: str
    declaration_fact_id: str
    as_of: datetime
    known_as_of: datetime
    input_hash: str
    opening_claims: OpeningClaimsReconciliation
    derived_closes: tuple[EconomicCloseClaims, ...]
    pools: tuple[EconomicClosePool, ...]
    selected_allocations_within_economic_budgets: bool
    all_scoped_new_close_pools_settled: bool
    issues: tuple[str, ...]
    source_validation: str = "importer_asserted"
    selection_only: bool = True
    ratio_wire_version: str = RATIO_WIRE_VERSION
    required_next_checks: tuple[str, ...] = (
        "fill_prefix_coverage",
        "cash_coverage",
        "source_overlap",
        "wallet_reconciliation",
        "shared_spot_inventory",
        "fx",
        "marks",
        "account_equity",
        "period_pnl",
    )


def match_source_close_settlements(
    declaration,
    selections=(),
    *,
    cash_events=(),
    specifications=(),
    fills=(),
    positions=(),
    as_of,
    known_as_of,
):
    selections, cash_events, specifications = (
        tuple(selections),
        tuple(cash_events),
        tuple(specifications),
    )
    fills, positions = tuple(fills), tuple(positions)
    source = reconcile_opening_claims(
        declaration,
        selections,
        cash_events=cash_events,
        specifications=specifications,
        fills=fills,
        positions=positions,
        as_of=as_of,
        known_as_of=known_as_of,
    )
    derived, issues = _derive_economic_traces(
        declaration, specifications, fills, positions, as_of=as_of, known_as_of=known_as_of
    )
    issues.update(source.issues)
    by_cash = {row.fact_id: row for row in cash_events}
    event_status = {
        (row.selection_fact_id, row.cash_fact_id): row.remaining_issues for row in source.events
    }
    entries = tuple(
        (selected.fact_id, group.cash_fact_id, item)
        for selected in selections
        for group in selected.fact.selection.groups
        for item in group.allocations
    )
    pools, pool_issues = _match_economic_pools(
        derived, {row.spec_id: row for row in specifications}, by_cash, entries, event_status
    )
    issues.update(pool_issues)
    result = SourceCloseSettlementMatch(
        VERSION,
        source.account_id,
        source.declaration_fact_id,
        as_of,
        known_as_of,
        body_hash(
            (
                VERSION,
                RATIO_WIRE_VERSION,
                source.input_hash,
                tuple(result_values(row) for _, row in sorted(derived.items())),
            )
        ),
        source,
        tuple(row for _, row in sorted(derived.items())),
        pools,
        not issues,
        not issues and all(row.remaining_selected_close_amount.numerator == 0 for row in pools),
        tuple(sorted(issues)),
    )
    # Complete result bounds include pooled sums, not only individual closes.
    # The new ratio contract preserves values that fit; only a true bounded
    # output overflow fails. Never round, drop a pool, or disable global limits.
    result_values(result)
    return result


def _derive_economic_traces(declaration, specifications, fills, positions, *, as_of, known_as_of):
    """One source convention per declared derivative, never a selectable accounting method."""
    data = declaration.fact.declarations
    by_position = {row.fact_id: row for row in positions}
    if len(by_position) != len(positions):
        raise ValueError("source_close_duplicate_position_selection")
    by_spec = {row.spec_id: row for row in specifications}
    policies = {row.spec_id: row.settlement_mode for row in data.valuation_policies}
    conventions = {row.spec_id: row for row in data.economic_conventions}
    derived, issues = {}, set()
    for spec_id in data.universe.spec_ids:
        spec, convention = by_spec.get(spec_id), conventions.get(spec_id)
        if spec is None:
            issues.add("source_close_specification_missing:" + spec_id)
            continue
        if spec.payoff == "SPOT":
            continue
        if (
            convention is None
            or policies.get(spec_id) != "REALIZED_ON_CLOSE"
            or convention.economic_entry_method == "UNKNOWN"
            or convention.settlement_rounding not in {"EXACT", "PER_CLOSE_QUANTUM"}
        ):
            issues.add("source_close_convention_unsupported_or_missing:" + spec_id)
            continue
        basis = by_position.get(convention.position_basis_fact_id)
        if basis is None:
            issues.add("source_close_position_missing:" + spec_id)
            continue
        derived[spec_id] = derive_economic_close_claims(
            declaration,
            basis,
            (row for row in fills if row.specification.spec_id == spec_id),
            as_of=as_of,
            known_as_of=known_as_of,
        )
    return derived, issues


def _match_economic_pools(derived, by_spec, by_cash, entries, event_status):
    """Shared pool math over retained allocation identities and validated source events.

    Entries may come from full selections or explicit historical internal views;
    this helper never fabricates a shortened PublishedReportInput.
    """
    allocations, referenced = {}, {}
    for selected_id, cash_id, item in entries:
        if item.purpose != "DERIVATIVE_REALIZED":
            continue
        key = item.spec_id, tuple(sorted(item.fill_fact_ids))
        allocations.setdefault(key, []).append((selected_id, cash_id, item))
        for fact_id in item.fill_fact_ids:
            referenced.setdefault((item.spec_id, fact_id), set()).add(key)
    pools, covered, issues = [], set(), set()
    for (spec_id, fact_ids), entries in sorted(allocations.items()):
        problems = set()
        trace = derived.get(spec_id)
        closes = {row.close_fact_id: row for row in trace.claims} if trace else {}
        spec = by_spec.get(spec_id)
        currency = spec.settlement_currency if spec else "unknown"
        actual = sum((Fraction(row.wallet_delta) for _, _, row in entries), Fraction())
        expected = None
        if not trace or any(ref not in closes for ref in fact_ids):
            problems.add("source_close_reference_not_a_scoped_economic_close")
        else:
            values = [
                Fraction(
                    closes[ref].amount.economic_amount.numerator,
                    closes[ref].amount.economic_amount.denominator,
                )
                for ref in fact_ids
            ]
            expected = sum(values, Fraction())
            # Opposite-sign entitlements cannot be erased by one zero/net
            # allocation. Split into same-sign pools and explicit gross source
            # components; netting an unexplained receivable/payable is unsafe.
            if any(value > 0 for value in values) and any(value < 0 for value in values):
                problems.add("source_close_mixed_sign_pool_requires_gross_components")
        if any(len(referenced[(spec_id, ref)]) > 1 for ref in fact_ids):
            problems.add("source_close_overlapping_pools")
        for selected_id, cash_id, _ in entries:
            if event_status.get((selected_id, cash_id), ("source_budget_missing",)):
                problems.add("source_close_source_event_unreconciled")
            cash = by_cash.get(cash_id)
            if cash is None:
                problems.add("source_close_cash_missing")
            elif trace and cash.event.source != trace.source:
                problems.add("source_close_cash_source_mismatch")
        if expected is not None:
            if any(Fraction(row.wallet_delta) * expected < 0 for _, _, row in entries):
                problems.add("source_close_payment_sign_mismatch")
            if abs(actual) > abs(expected) or (
                expected == 0 and any(row.wallet_delta != 0 for _, _, row in entries)
            ):
                problems.add("source_close_economic_budget_exceeded")
        valid = not problems
        covered.update((spec_id, ref) for ref in fact_ids if ref in closes)
        pool = EconomicClosePool(
            spec_id,
            currency,
            fact_ids,
            tuple(sorted((s, c, row.allocation_id) for s, c, row in entries)),
            ExactAmount.of(expected) if expected is not None else None,
            ExactAmount.of(actual),
            ExactAmount.of(expected - actual) if valid else None,
            valid,
            tuple(sorted(problems)),
        )
        pools.append(pool)
        issues.update(problem + ":" + spec_id for problem in problems)
    for spec_id, trace in sorted(derived.items()):
        for claim in trace.claims:
            if (spec_id, claim.close_fact_id) in covered:
                continue
            pools.append(
                EconomicClosePool(
                    spec_id,
                    trace.currency,
                    (claim.close_fact_id,),
                    (),
                    claim.amount.economic_amount,
                    ExactAmount.of(Fraction()),
                    claim.amount.economic_amount,
                    True,
                    (),
                )
            )
    pools = tuple(sorted(pools, key=lambda row: (row.spec_id, row.close_fact_ids)))
    return pools, issues
