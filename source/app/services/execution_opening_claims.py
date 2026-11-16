"""Reconcile v2 opening-claim mappings against actual source component budgets.

Opening balances are not this period's new profit. Classification links never
create cash. The output covers selected payments of declared opening claims;
new-close accruals, complete cash/fill coverage and account equity are separate.
"""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from app.domain.execution.contracts import utc
from app.domain.execution.positions import ExactAmount
from app.repositories.execution_basis import economic_values
from app.schemas.execution_account_boundaries import AccountDeclarationsV2, SettlementSelectionV2
from app.schemas.execution_basis import PositionOpeningInput
from app.schemas.execution_basis_api import PublishedBasis
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_import import SpecificationInput, StoredFill, body_hash, canonical
from app.schemas.execution_report_inputs import (
    DeclarationFact,
    PublishedReportInput,
    SettlementSelectionFact,
)
from app.schemas.execution_settlement import SettlementSelectionInput
from app.services.execution_settlement import EventBudget, reconcile_settlements

VERSION = "opening-close-claims-source-reconciliation-v1"


@dataclass(frozen=True)
class OpeningClaimBalance:
    claim_id: str
    source: str
    source_claim_id: str
    spec_id: str
    currency: str
    opening_amount: ExactAmount
    selected_settlement: ExactAmount
    remaining_opening_claim: ExactAmount
    allocation_keys: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class OpeningClaimSubtotal:
    currency: str
    opening_net: ExactAmount
    selected_settlement_net: ExactAmount
    remaining_net: ExactAmount
    remaining_gross_magnitude: ExactAmount


@dataclass(frozen=True)
class ClaimMappingEvent:
    selection_fact_id: str
    cash_fact_id: str
    original_source_budget: EventBudget
    resolved_opening_allocation_ids: tuple[str, ...]
    remaining_issues: tuple[str, ...]


@dataclass(frozen=True)
class OpeningClaimsReconciliation:
    formula_version: str
    account_id: str
    declaration_fact_id: str
    opening_at: datetime
    opening_known_at: datetime
    opening_claim_set_declared_complete: bool
    as_of: datetime
    known_as_of: datetime
    input_hash: str
    events: tuple[ClaimMappingEvent, ...]
    claims: tuple[OpeningClaimBalance, ...]
    subtotals: tuple[OpeningClaimSubtotal, ...]
    selected_source_amounts_reconciled: bool
    issues: tuple[str, ...]
    source_validation: str = "importer_asserted"
    selection_only: bool = True
    required_next_checks: tuple[str, ...] = (
        "all_cash_settlement_coverage",
        "all_close_accrual_coverage",
        "new_close_economic_matching",
        "source_overlap",
        "wallet_reconciliation",
        "fx",
        "account_equity",
    )


def _published(value, kind):
    if not isinstance(value, PublishedReportInput):
        raise ValueError("opening_claim_retained_input_required")
    value = PublishedReportInput.model_validate(canonical(value))
    if not isinstance(value.fact, kind) or body_hash(value.fact) != value.economic_hash:
        raise ValueError("opening_claim_input_corrupt_or_wrong_kind")
    return value


def reconcile_opening_claims(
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
    utc(as_of)
    utc(known_as_of)
    if as_of > known_as_of:
        raise ValueError("opening_claim_cutoffs_invalid")
    declaration = _published(declaration, DeclarationFact)
    data = declaration.fact.declarations
    if not isinstance(data, AccountDeclarationsV2):
        raise ValueError("opening_claim_v2_declaration_required")
    account, opening = declaration.fact.account_id, data.claims_opening
    if not data.universe.from_exclusive <= as_of <= data.universe.through_inclusive:
        raise ValueError("opening_claim_valuation_outside_universe")
    if declaration.known_at > known_as_of:
        raise ValueError("opening_claim_context_not_yet_known")
    selections, cash_events = tuple(selections), tuple(cash_events)
    specifications, fills, positions = tuple(specifications), tuple(fills), tuple(positions)
    if (
        max(len(selections), len(specifications), len(positions)) > 1000
        or max(len(cash_events), len(fills)) > 100000
    ):
        raise ValueError("opening_claim_input_budget_exceeded")
    terms = {}
    for spec in specifications:
        if not isinstance(spec, SpecificationInput):
            raise ValueError("opening_claim_specification_required")
        spec = SpecificationInput.model_validate(canonical(spec))
        if spec.spec_id in terms:
            raise ValueError("opening_claim_duplicate_specification")
        terms[spec.spec_id] = spec
    checked_positions, checked_fills = [], []
    for row in positions:
        if not isinstance(row, PublishedBasis):
            raise ValueError("opening_claim_retained_position_required")
        row = PublishedBasis.model_validate(canonical(row))
        if (
            not isinstance(row.fact, PositionOpeningInput)
            or body_hash(economic_values(row.fact)) != row.economic_hash
        ):
            raise ValueError("opening_claim_position_corrupt")
        if row.fact.account_id != account or row.known_at > known_as_of:
            raise ValueError("opening_claim_position_scope_invalid")
        if terms.get(row.fact.specification.spec_id) != row.fact.specification:
            raise ValueError("opening_claim_specification_scope_invalid")
        checked_positions.append(row)
    for row in fills:
        if not isinstance(row, StoredFill):
            raise ValueError("opening_claim_retained_fill_required")
        row = StoredFill.model_validate(canonical(row))
        if body_hash(dict(fill=row.fill, specification=row.specification)) != row.economic_hash:
            raise ValueError("opening_claim_fill_corrupt")
        if row.fill.account_id != account or row.known_at > known_as_of:
            raise ValueError("opening_claim_fill_scope_invalid")
        if terms.get(row.specification.spec_id) != row.specification:
            raise ValueError("opening_claim_specification_scope_invalid")
        checked_fills.append(row)
    positions, fills = tuple(checked_positions), tuple(checked_fills)
    claims = {item.claim_id: item for item in opening.claims}
    for claim in claims.values():
        spec = terms.get(claim.spec_id)
        if spec is None or spec.payoff == "SPOT" or spec.settlement_currency != claim.currency:
            raise ValueError("opening_claim_specification_scope_invalid")
    cash, economic_cash = {}, set()
    for row in cash_events:
        if not isinstance(row, StoredCashEvent):
            raise ValueError("opening_claim_retained_cash_required")
        row = StoredCashEvent.model_validate(canonical(row))
        if body_hash(row.event) != row.economic_hash:
            raise ValueError("opening_claim_cash_corrupt")
        event = row.event
        if (
            event.account_id != account
            or event.kind != "SETTLEMENT"
            or not opening.effective_at < event.effective_at <= as_of
            or row.known_at > known_as_of
        ):
            raise ValueError("opening_claim_cash_scope_invalid")
        key = event.source, event.account_id, event.event_id
        if row.fact_id in cash or key in economic_cash:
            raise ValueError("opening_claim_duplicate_cash_selection")
        cash[row.fact_id] = row
        economic_cash.add(key)
    selected, group_owners = {}, {}
    for value in selections:
        value = _published(value, SettlementSelectionFact)
        choice = value.fact.selection
        if not isinstance(choice, SettlementSelectionV2):
            raise ValueError("opening_claim_v2_selection_required")
        if (
            value.fact.account_id != account
            or choice.from_exclusive < opening.effective_at
            or choice.through_inclusive > as_of
        ):
            raise ValueError("opening_claim_selection_scope_invalid")
        if value.known_at > known_as_of or value.known_at < declaration.known_at:
            raise ValueError("opening_claim_selection_knowledge_invalid")
        if value.fact_id in selected:
            raise ValueError("opening_claim_duplicate_selection")
        for group in choice.groups:
            if group.cash_fact_id in group_owners:
                raise ValueError("opening_claim_cash_classified_twice")
            row = cash.get(group.cash_fact_id)
            if row is not None and row.known_at > value.known_at:
                raise ValueError("opening_claim_selection_precedes_cash_knowledge")
            group_owners[group.cash_fact_id] = value.fact_id
        selected[value.fact_id] = value
    paid, keys, events, issues = {}, {}, [], set()
    for fact_id in sorted(set(cash) - set(group_owners)):
        issues.add("opening_claim_cash_classification_missing:" + fact_id)
    sources_by_currency = {}
    for row in cash.values():
        sources_by_currency.setdefault(row.event.currency, set()).add(row.event.source)
    for currency, sources in sources_by_currency.items():
        if len(sources) > 1:
            issues.add("opening_claim_source_overlap_unresolved:" + currency)
    for value in sorted(selected.values(), key=lambda row: row.fact_id):
        choice = value.fact.selection
        # Explicit INTERNAL budget projection only. Preserve OTHER and all
        # original amounts; v1's public consumer continues rejecting v2 DTOs.
        # Its unresolved-purpose result is refined only after all v2 reference,
        # source, component, dimension and aggregate claim checks below pass.
        budget_selection = SettlementSelectionInput.model_validate(
            canonical(choice.model_dump(exclude={"version", "claim_mappings"}))
        )
        budget = reconcile_settlements(
            budget_selection,
            accepted_at=value.known_at,
            recorded_by=value.recorded_by,
            known_as_of=known_as_of,
            cash_events=tuple(
                cash[g.cash_fact_id] for g in choice.groups if g.cash_fact_id in cash
            ),
            fills=fills,
            positions=positions,
        )
        mapped = {link.allocation_id: link for link in choice.claim_mappings}
        groups = {group.cash_fact_id: group for group in choice.groups}
        for event_budget in budget.events:
            group = groups[event_budget.cash_fact_id]
            problems = set(event_budget.issues)
            resolved = []
            for allocation in group.allocations:
                link = mapped.get(allocation.allocation_id)
                if link is None:
                    continue
                if link.opening_declaration_fact_id != declaration.fact_id:
                    raise ValueError("opening_claim_declaration_reference_mismatch")
                claim = claims.get(link.opening_claim_id)
                row = cash.get(group.cash_fact_id)
                if claim is None:
                    raise ValueError("opening_claim_reference_missing")
                if row is None:
                    continue
                spec = terms[claim.spec_id]
                if (
                    row.event.source != claim.source
                    or row.event.currency != claim.currency
                    or (
                        row.event.instrument_id is not None
                        and row.event.instrument_id != spec.instrument_id
                    )
                ):
                    raise ValueError("opening_claim_mapping_dimension_mismatch")
                if problems - {"settlement_purpose_unresolved"}:
                    continue
                amount, maximum = Fraction(allocation.wallet_delta), Fraction(claim.signed_amount)
                total = paid.get(claim.claim_id, Fraction()) + amount
                if amount * maximum < 0 or abs(total) > abs(maximum):
                    raise ValueError("opening_claim_aggregate_budget_exceeded")
                paid[claim.claim_id] = total
                keys.setdefault(claim.claim_id, []).append(
                    (value.fact_id, row.fact_id, allocation.allocation_id)
                )
                resolved.append(allocation.allocation_id)
            if all(a.purpose != "OTHER" or a.allocation_id in resolved for a in group.allocations):
                problems.discard("settlement_purpose_unresolved")
            issues.update(problem + ":" + group.cash_fact_id for problem in problems)
            events.append(
                ClaimMappingEvent(
                    value.fact_id,
                    group.cash_fact_id,
                    event_budget,
                    tuple(resolved),
                    tuple(sorted(problems)),
                )
            )
        # Retain non-event issues (e.g. ambiguous sources, missing spot legs).
        event_issues = {
            problem + ":" + event.cash_fact_id
            for event in budget.events
            for problem in event.issues
        }
        issues.update(set(budget.issues) - event_issues)
    if not opening.complete_account_claim_set:
        issues.add("opening_claim_set_declared_incomplete")
    rows, totals = [], {}
    for claim in sorted(claims.values(), key=lambda item: item.claim_id):
        initial = Fraction(claim.signed_amount)
        settled = paid.get(claim.claim_id, Fraction())
        remaining = initial - settled
        rows.append(
            OpeningClaimBalance(
                claim.claim_id,
                claim.source,
                claim.source_claim_id,
                claim.spec_id,
                claim.currency,
                ExactAmount.of(initial),
                ExactAmount.of(settled),
                ExactAmount.of(remaining),
                tuple(sorted(keys.get(claim.claim_id, ()))),
            )
        )
        total = totals.setdefault(claim.currency, [Fraction(), Fraction(), Fraction(), Fraction()])
        for index, component in enumerate((initial, settled, remaining, abs(remaining))):
            total[index] += component
    return OpeningClaimsReconciliation(
        VERSION,
        account,
        declaration.fact_id,
        opening.effective_at,
        declaration.known_at,
        opening.complete_account_claim_set,
        as_of,
        known_as_of,
        body_hash(
            (
                declaration,
                tuple(selected[key] for key in sorted(selected)),
                tuple(cash[key] for key in sorted(cash)),
                tuple(terms[key] for key in sorted(terms)),
                tuple(sorted(fills, key=lambda row: row.fact_id)),
                tuple(sorted(positions, key=lambda row: row.fact_id)),
                as_of,
                known_as_of,
            )
        ),
        tuple(events),
        tuple(rows),
        tuple(
            OpeningClaimSubtotal(currency, *(ExactAmount.of(item) for item in values))
            for currency, values in sorted(totals.items())
        ),
        not issues,
        tuple(sorted(issues)),
    )
