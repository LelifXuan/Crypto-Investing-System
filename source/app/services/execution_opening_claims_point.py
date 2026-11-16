"""Historical opening-claim payments from a complete immutable capture.

An internal budget view can end at the valuation time; the original published
selection is never replaced, shortened, rehashed or given a fabricated receipt.
This is one native component of reconstruction, not equity or period PnL.
"""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from app.domain.execution.contracts import utc
from app.domain.execution.positions import ExactAmount
from app.schemas.execution_account_boundaries import AccountDeclarationsV2, SettlementSelectionV2
from app.schemas.execution_derived_values import VERSION as RATIO_WIRE_VERSION
from app.schemas.execution_derived_values import result_values
from app.schemas.execution_import import body_hash, canonical
from app.schemas.execution_settlement import SettlementSelectionInput
from app.services.execution_capture_integrity import verify_execution_capture
from app.services.execution_settlement import EventBudget, reconcile_settlements

VERSION = "captured-opening-claims-point-v1"


@dataclass(frozen=True)
class PointIssue:
    code: str
    selection_fact_id: str | None = None
    cash_fact_id: str | None = None
    claim_id: str | None = None


@dataclass(frozen=True)
class SelectionPointView:
    original_fact_id: str
    original_economic_hash: str
    original_known_at: datetime
    original_from_exclusive: datetime
    original_through_inclusive: datetime
    budget_from_exclusive: datetime
    budget_through_inclusive: datetime
    cash_fact_ids: tuple[str, ...]
    status: str = "internal_projection_not_published_fact"


@dataclass(frozen=True)
class OpeningClaimAtPoint:
    claim_id: str
    source: str
    spec_id: str
    currency: str
    declared_opening: ExactAmount
    validated_selected_payments: ExactAmount
    residual_if_selected_payments_complete: ExactAmount
    allocation_keys: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class OpeningClaimNativePoint:
    currency: str
    residual_net: ExactAmount
    residual_gross_magnitude: ExactAmount


@dataclass(frozen=True)
class PointSourceEvent:
    selection_fact_id: str
    cash_fact_id: str
    original_source_budget: EventBudget
    remaining_issues: tuple[str, ...]


@dataclass(frozen=True)
class OpeningClaimsAtPoint:
    formula_version: str
    account_id: str
    declaration_fact_id: str
    opening_at: datetime
    valuation_at: datetime
    known_as_of: datetime
    capture_through: datetime
    capture_header_hash: str
    capture_facts_digest: str
    input_hash: str
    original_selection_fact_ids: tuple[str, ...]
    views: tuple[SelectionPointView, ...]
    source_events: tuple[PointSourceEvent, ...]
    claims: tuple[OpeningClaimAtPoint, ...]
    native_totals: tuple[OpeningClaimNativePoint, ...] | None
    selected_payments_valid: bool
    issues: tuple[PointIssue, ...]
    ratio_wire_version: str = RATIO_WIRE_VERSION
    source_validation: str = "importer_asserted"
    required_next_checks: tuple[str, ...] = (
        "cash_coverage",
        "new_close_accruals",
        "fill_coverage",
        "wallet_reconciliation",
        "liabilities",
        "marks",
        "fx",
        "account_equity",
        "period_pnl",
    )


def project_opening_claims_at(capture, *, valuation_at):
    capture = verify_execution_capture(capture)
    utc(valuation_at)
    header = capture.header
    if not header.plan.period_start <= valuation_at <= header.plan.period_end:
        raise ValueError("opening_point_outside_capture_period")
    data = header.declaration.fact.declarations
    if not isinstance(data, AccountDeclarationsV2):
        raise ValueError("opening_point_v2_declaration_required")
    opening = data.claims_opening
    claims = {claim.claim_id: claim for claim in opening.claims}
    specs = {spec.spec_id: spec for spec in header.specifications}
    all_cash = {row.fact_id: row for row in capture.cash_events}
    active_cash = {
        key: row
        for key, row in all_cash.items()
        if row.event.kind == "SETTLEMENT"
        and opening.effective_at < row.event.effective_at <= valuation_at
    }
    fills = {row.fact_id: row for row in capture.fills if row.fill.executed_at <= valuation_at}
    issues, views, events, chosen = [], [], [], {}
    for claim in claims.values():
        spec = specs.get(claim.spec_id)
        if spec is None or spec.payoff == "SPOT" or spec.settlement_currency != claim.currency:
            issues.append(PointIssue("point_claim_specification_invalid", claim_id=claim.claim_id))
    sources_by_currency = {}
    for row in active_cash.values():
        sources_by_currency.setdefault(row.event.currency, set()).add(row.event.source)
    for currency, sources in sorted(sources_by_currency.items()):
        if len(sources) > 1:
            issues.append(PointIssue("point_source_overlap_unresolved:" + currency))
    originals = sorted(header.selections, key=lambda row: row.fact_id)
    owners = {}
    for original in originals:
        selection = original.fact.selection
        if not isinstance(selection, SettlementSelectionV2):
            raise ValueError("opening_point_v2_selection_required")
        groups = []
        for group in selection.groups:
            row = all_cash.get(group.cash_fact_id)
            if row is None:
                # With no event timestamp there is no safe basis for declaring
                # this reference a future event and ignoring it at an old point.
                issues.append(
                    PointIssue(
                        "point_cash_reference_unavailable", original.fact_id, group.cash_fact_id
                    )
                )
                continue
            if row.event.effective_at > valuation_at:
                continue
            if row.event.kind != "SETTLEMENT" or row.event.effective_at <= opening.effective_at:
                issues.append(
                    PointIssue("point_cash_scope_invalid", original.fact_id, group.cash_fact_id)
                )
                continue
            groups.append(group)
            owners.setdefault(group.cash_fact_id, set()).add(original.fact_id)
        chosen[original.fact_id] = tuple(groups)
    for cash_id in sorted(set(active_cash) - set(owners)):
        issues.append(PointIssue("point_cash_classification_missing", cash_fact_id=cash_id))
    for cash_id, versions in sorted(owners.items()):
        if len(versions) > 1:
            issues.append(PointIssue("point_cash_classified_twice", cash_fact_id=cash_id))
    paid, allocation_keys = {}, {}
    for original in originals:
        selection = original.fact.selection
        groups = chosen[original.fact_id]
        if not groups:
            continue
        end = min(selection.through_inclusive, valuation_at)
        if selection.from_exclusive > end:
            issues.append(PointIssue("point_selection_interval_invalid", original.fact_id))
            continue
        views.append(
            SelectionPointView(
                original.fact_id,
                original.economic_hash,
                original.known_at,
                selection.from_exclusive,
                selection.through_inclusive,
                selection.from_exclusive,
                end,
                tuple(group.cash_fact_id for group in groups),
            )
        )
        mappings = {item.allocation_id: item for item in selection.claim_mappings}
        eligible = []
        for group in groups:
            if len(owners[group.cash_fact_id]) > 1:
                continue
            if active_cash[group.cash_fact_id].known_at > original.known_at:
                issues.append(
                    PointIssue(
                        "point_selection_precedes_cash_knowledge",
                        original.fact_id,
                        group.cash_fact_id,
                    )
                )
                continue
            eligible.append(group)
        if not eligible:
            continue
        budget_view = SettlementSelectionInput.model_validate(
            dict(
                selection_id=selection.selection_id,
                account_id=selection.account_id,
                source=selection.source,
                from_exclusive=selection.from_exclusive,
                through_inclusive=end,
                groups=[canonical(group) for group in eligible],
            )
        )
        # Keep related spot legs together and validate one source budget per
        # original selection. Index references rather than rescanning all fills
        # for every cash event. Future groups never enter this point's view.
        references = {
            ref for group in eligible for item in group.allocations for ref in item.fill_fact_ids
        }
        try:
            budget = reconcile_settlements(
                budget_view,
                accepted_at=original.known_at,
                recorded_by=original.recorded_by,
                known_as_of=header.plan.known_as_of,
                cash_events=tuple(active_cash[group.cash_fact_id] for group in eligible),
                fills=tuple(fills[ref] for ref in sorted(references) if ref in fills),
                positions=header.positions,
            )
        except ValueError as error:
            code = str(error)
            if not code.startswith(("settlement_", "ledger_")):
                raise
            issues.append(PointIssue(code, original.fact_id))
            continue
        by_cash = {item.cash_fact_id: item for item in budget.events}
        for group in eligible:
            cash_id = group.cash_fact_id
            row = active_cash[cash_id]
            event_budget = by_cash[cash_id]
            problems = set(event_budget.issues)
            resolved = set()
            for allocation in group.allocations:
                link = mappings.get(allocation.allocation_id)
                if link is None:
                    continue
                claim = claims.get(link.opening_claim_id)
                if link.opening_declaration_fact_id != header.declaration.fact_id or claim is None:
                    issues.append(
                        PointIssue(
                            "point_claim_reference_mismatch",
                            original.fact_id,
                            cash_id,
                            link.opening_claim_id,
                        )
                    )
                    continue
                spec = specs.get(claim.spec_id)
                if (
                    spec is None
                    or spec.payoff == "SPOT"
                    or spec.settlement_currency != claim.currency
                    or row.event.currency != claim.currency
                    or row.event.source != claim.source
                    or (
                        row.event.instrument_id is not None
                        and row.event.instrument_id != spec.instrument_id
                    )
                ):
                    issues.append(
                        PointIssue(
                            "point_claim_dimension_mismatch",
                            original.fact_id,
                            cash_id,
                            claim.claim_id,
                        )
                    )
                    continue
                if problems - {"settlement_purpose_unresolved"}:
                    continue
                amount, maximum = Fraction(allocation.wallet_delta), Fraction(claim.signed_amount)
                total = paid.get(claim.claim_id, Fraction()) + amount
                if amount * maximum < 0 or abs(total) > abs(maximum):
                    issues.append(
                        PointIssue(
                            "point_claim_budget_exceeded", original.fact_id, cash_id, claim.claim_id
                        )
                    )
                    continue
                paid[claim.claim_id] = total
                allocation_keys.setdefault(claim.claim_id, []).append(
                    (original.fact_id, cash_id, allocation.allocation_id)
                )
                resolved.add(allocation.allocation_id)
            if all(a.purpose != "OTHER" or a.allocation_id in resolved for a in group.allocations):
                problems.discard("settlement_purpose_unresolved")
            issues.extend(PointIssue(code, original.fact_id, cash_id) for code in sorted(problems))
            events.append(
                PointSourceEvent(original.fact_id, cash_id, event_budget, tuple(sorted(problems)))
            )
        event_issues = {
            code + ":" + item.cash_fact_id for item in budget.events for code in item.issues
        }
        issues.extend(
            PointIssue(code, original.fact_id) for code in budget.issues if code not in event_issues
        )
    if not opening.complete_account_claim_set:
        issues.append(PointIssue("point_opening_claim_set_incomplete"))
    balances, totals = [], {}
    for claim in sorted(claims.values(), key=lambda item: item.claim_id):
        initial, settled = Fraction(claim.signed_amount), paid.get(claim.claim_id, Fraction())
        residual = initial - settled
        balances.append(
            OpeningClaimAtPoint(
                claim.claim_id,
                claim.source,
                claim.spec_id,
                claim.currency,
                ExactAmount.of(initial),
                ExactAmount.of(settled),
                ExactAmount.of(residual),
                tuple(sorted(allocation_keys.get(claim.claim_id, ()))),
            )
        )
        current = totals.setdefault(claim.currency, [Fraction(), Fraction()])
        current[0] += residual
        current[1] += abs(residual)
    result = OpeningClaimsAtPoint(
        VERSION,
        header.account_id,
        header.declaration.fact_id,
        opening.effective_at,
        valuation_at,
        header.plan.known_as_of,
        header.plan.period_end,
        header.header_hash,
        capture.seal.facts_digest,
        body_hash(
            (
                VERSION,
                RATIO_WIRE_VERSION,
                header.header_hash,
                capture.seal.facts_digest,
                valuation_at,
            )
        ),
        tuple(row.fact_id for row in originals),
        tuple(views),
        tuple(events),
        tuple(balances),
        None
        if issues
        else tuple(
            OpeningClaimNativePoint(currency, ExactAmount.of(net), ExactAmount.of(gross))
            for currency, (net, gross) in sorted(totals.items())
        ),
        not issues,
        tuple(issues),
    )
    result_values(result)
    return result
