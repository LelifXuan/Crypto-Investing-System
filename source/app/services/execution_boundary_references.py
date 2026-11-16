"""Resolve versioned boundary references inside the report-input writer transaction."""

from dataclasses import dataclass
from fractions import Fraction

from sqlalchemy import select

from app.db.models.execution_basis import BasisFact
from app.db.models.execution_report_inputs import ReportInputFact
from app.repositories.execution_basis import BasisRepository
from app.schemas.execution_account_boundaries import AccountDeclarationsV2, SettlementSelectionV2
from app.schemas.execution_basis import PositionOpeningInput
from app.schemas.execution_report_inputs import DeclarationFact, SettlementSelectionFact


def scope_error():
    raise ValueError("report_input_reference_scope_invalid")


@dataclass(frozen=True)
class BoundaryReferences:
    declaration: AccountDeclarationsV2 | None
    positions: dict
    selection: SettlementSelectionV2 | None
    opening: object | None
    spec_ids: frozenset[str]

    def validate_dimensions(self, specifications, cash_by_id):
        if self.declaration is not None:
            for claim in self.declaration.claims_opening.claims:
                spec = specifications[claim.spec_id]
                if spec.payoff == "SPOT" or spec.settlement_currency != claim.currency:
                    scope_error()
            for convention in self.declaration.economic_conventions:
                spec = specifications[convention.spec_id]
                if (
                    spec.payoff == "SPOT"
                    or self.positions[convention.position_basis_fact_id].fact.specification != spec
                ):
                    scope_error()
        if self.selection is None or not self.selection.claim_mappings:
            return
        claims = {row.claim_id: row for row in self.opening.fact.declarations.claims_opening.claims}
        allocations = {
            item.allocation_id: (group.cash_fact_id, item)
            for group in self.selection.groups
            for item in group.allocations
        }
        assigned = {}
        for link in self.selection.claim_mappings:
            claim = claims[link.opening_claim_id]
            cash_id, allocation = allocations[link.allocation_id]
            event = cash_by_id[cash_id].event
            spec = specifications[claim.spec_id]
            if (
                event.currency != claim.currency
                or spec.settlement_currency != claim.currency
                or spec.payoff == "SPOT"
                or event.source != claim.source
                or event.effective_at <= self.opening.fact.declarations.claims_opening.effective_at
            ):
                scope_error()
            # Admission can reject a locally impossible claim attribution. It
            # does NOT verify the cash component budget or consume the claim;
            # alternative immutable selection versions remain independent.
            value, budget = Fraction(allocation.wallet_delta), Fraction(claim.signed_amount)
            assigned[claim.claim_id] = assigned.get(claim.claim_id, Fraction(0)) + value
            if value * budget < 0 or abs(assigned[claim.claim_id]) > abs(budget):
                raise ValueError("report_input_claim_mapping_budget_exceeded")


async def _selected_bases(repo, account_id, ids):
    result = {}
    basis_repo = BasisRepository(repo.session, repo.tenant_id)
    keys = sorted(ids)
    for offset in range(0, len(keys), 200):
        chosen = keys[offset : offset + 200]
        rows = list(
            await repo.session.scalars(
                select(BasisFact).where(
                    BasisFact.tenant_id == repo.tenant_id,
                    BasisFact.account_id == account_id,
                    BasisFact.fact_id.in_(chosen),
                )
            )
        )
        if len(rows) != len(chosen):
            raise ValueError("report_input_reference_unavailable")
        result.update((row.fact_id, row) for row in await basis_repo.read_many(rows))
    return result


async def prepare_boundary_references(repo, item, now):
    if isinstance(item, DeclarationFact) and isinstance(item.declarations, AccountDeclarationsV2):
        data = item.declarations
        positions = await _selected_bases(
            repo, item.account_id, {row.position_basis_fact_id for row in data.economic_conventions}
        )
        for convention in data.economic_conventions:
            basis = positions[convention.position_basis_fact_id]
            if basis.known_at > now:
                raise ValueError("report_input_ingestion_clock_regressed")
            if (
                not isinstance(basis.fact, PositionOpeningInput)
                or basis.fact.specification.spec_id != convention.spec_id
                or basis.fact.effective_at > data.universe.from_exclusive
                or convention.from_inclusive > basis.fact.effective_at
            ):
                scope_error()
        return BoundaryReferences(
            data,
            positions,
            None,
            None,
            frozenset(
                {row.spec_id for row in data.economic_conventions}
                | {row.spec_id for row in data.claims_opening.claims}
            ),
        )
    if isinstance(item, SettlementSelectionFact) and isinstance(
        item.selection, SettlementSelectionV2
    ):
        selected = item.selection
        if not selected.claim_mappings:
            return BoundaryReferences(None, {}, selected, None, frozenset())
        ref = selected.claim_mappings[0].opening_declaration_fact_id
        raw = await repo.session.scalar(
            select(ReportInputFact).where(
                ReportInputFact.tenant_id == repo.tenant_id,
                ReportInputFact.account_id == item.account_id,
                ReportInputFact.fact_id == ref,
            )
        )
        if raw is None:
            raise ValueError("report_input_reference_unavailable")
        (opening,) = await repo.read_many([raw])
        if opening.known_at > now:
            raise ValueError("report_input_ingestion_clock_regressed")
        if not isinstance(opening.fact, DeclarationFact) or not isinstance(
            opening.fact.declarations, AccountDeclarationsV2
        ):
            scope_error()
        claims = {row.claim_id: row for row in opening.fact.declarations.claims_opening.claims}
        if opening.fact.declarations.claims_opening.effective_at > selected.from_exclusive:
            scope_error()
        spec_ids = set()
        for link in selected.claim_mappings:
            if link.opening_claim_id not in claims:
                scope_error()
            spec_ids.add(claims[link.opening_claim_id].spec_id)
        return BoundaryReferences(None, {}, selected, opening, frozenset(spec_ids))
    return None
