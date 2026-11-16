"""Versioned account boundaries; old v1 payloads retain their exact structure."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Discriminator, Field, StrictBool, Tag, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_account_report import AccountDeclarationsInput
from app.schemas.execution_import import ExactInput, Identifier, LedgerDTO, StatementReference
from app.schemas.execution_settlement import SettlementSelectionInput


class OpeningCloseClaimInput(LedgerDTO):
    claim_id: Identifier
    source: Identifier
    source_claim_id: Identifier
    spec_id: Identifier
    currency: Identifier
    signed_amount: ExactInput
    evidence: StatementReference

    @model_validator(mode="after")
    def nonzero_balance(self):
        if self.signed_amount == 0:
            raise ValueError("boundary_zero_claim_use_empty_set")
        return self


class CloseClaimsOpeningInput(LedgerDTO):
    effective_at: datetime
    complete_account_claim_set: StrictBool
    claims: tuple[OpeningCloseClaimInput, ...] = Field(max_length=2000)
    evidence: StatementReference

    @model_validator(mode="after")
    def unique_gross_claims(self):
        utc(self.effective_at)
        ids = [item.claim_id for item in self.claims]
        economic = [(item.source, item.source_claim_id) for item in self.claims]
        if len(set(ids)) != len(ids) or len(set(economic)) != len(economic):
            raise ValueError("boundary_claim_identity_duplicate")
        return self


class EconomicConventionInput(LedgerDTO):
    spec_id: Identifier
    position_basis_fact_id: Identifier
    source: Identifier
    # No accounting-method fallback. UNKNOWN can be registered as a fact but
    # cannot produce an economic close entitlement or reconstructed equity.
    economic_entry_method: Literal["AVG_COST", "FIFO", "UNKNOWN"]
    settlement_rounding: Literal["EXACT", "PER_CLOSE_QUANTUM", "NET_EVENT_UNSUPPORTED", "UNKNOWN"]
    settlement_quantum: ExactInput | None
    rounding_mode: (
        Literal["TOWARD_ZERO", "FLOOR", "CEILING", "HALF_EVEN", "HALF_AWAY_FROM_ZERO"] | None
    )
    from_inclusive: datetime
    through_inclusive: datetime
    evidence: StatementReference

    @model_validator(mode="after")
    def interval(self):
        utc(self.from_inclusive)
        utc(self.through_inclusive)
        if self.from_inclusive > self.through_inclusive:
            raise ValueError("boundary_convention_interval_invalid")
        if self.settlement_rounding == "PER_CLOSE_QUANTUM":
            if (
                self.settlement_quantum is None
                or self.settlement_quantum <= 0
                or self.rounding_mode is None
            ):
                raise ValueError("boundary_source_quantization_required")
        elif self.settlement_quantum is not None or self.rounding_mode is not None:
            raise ValueError("boundary_source_quantization_inapplicable")
        return self


class AccountDeclarationsV2(AccountDeclarationsInput):
    version: Literal["account-declarations-v2"]
    claims_opening: CloseClaimsOpeningInput
    economic_conventions: tuple[EconomicConventionInput, ...] = Field(max_length=1000)

    @model_validator(mode="after")
    def boundary_scope(self):
        scope = self.universe
        if self.claims_opening.effective_at > scope.from_exclusive:
            raise ValueError("boundary_claim_basis_after_period_start")
        ids = [item.spec_id for item in self.economic_conventions]
        if len(set(ids)) != len(ids):
            raise ValueError("boundary_convention_selection_ambiguous")
        modes = {item.spec_id: item.settlement_mode for item in self.valuation_policies}
        for item in self.economic_conventions:
            if item.spec_id not in scope.spec_ids or item.spec_id not in modes:
                raise ValueError("boundary_convention_outside_valuation_scope")
            if (
                item.from_inclusive > scope.from_exclusive
                or item.through_inclusive != scope.through_inclusive
            ):
                raise ValueError("boundary_convention_period_uncovered")
            if (
                modes[item.spec_id] != "REALIZED_ON_CLOSE"
                and item.economic_entry_method != "UNKNOWN"
            ):
                raise ValueError("boundary_unsupported_settlement_method")
        for claim in self.claims_opening.claims:
            if claim.spec_id not in scope.spec_ids or claim.currency not in scope.currencies:
                raise ValueError("boundary_claim_outside_universe")
        return self


def declaration_version(value):
    if isinstance(value, dict):
        return value.get("version", "account-declarations-v1")
    return getattr(value, "version", "account-declarations-v1")


VersionedDeclarations = Annotated[
    Annotated[AccountDeclarationsInput, Tag("account-declarations-v1")]
    | Annotated[AccountDeclarationsV2, Tag("account-declarations-v2")],
    Discriminator(declaration_version),
]


class OpeningClaimAllocationLink(LedgerDTO):
    allocation_id: Identifier
    opening_declaration_fact_id: Identifier
    opening_claim_id: Identifier


class SettlementSelectionV2(SettlementSelectionInput):
    version: Literal["settlement-selection-v2"]
    claim_mappings: tuple[OpeningClaimAllocationLink, ...] = Field(max_length=10000)

    @model_validator(mode="after")
    def mappings_refine_existing_allocations(self):
        allocated = {
            item.allocation_id: item for group in self.groups for item in group.allocations
        }
        ids = [item.allocation_id for item in self.claim_mappings]
        if len(set(ids)) != len(ids):
            raise ValueError("boundary_claim_mapping_duplicate")
        if len({item.opening_declaration_fact_id for item in self.claim_mappings}) > 1:
            raise ValueError("boundary_multiple_opening_claim_bases")
        for link in self.claim_mappings:
            allocation = allocated.get(link.allocation_id)
            if allocation is None or allocation.purpose != "OTHER":
                raise ValueError("boundary_mapping_requires_existing_other_allocation")
        return self


def selection_version(value):
    if isinstance(value, dict):
        return value.get("version", "settlement-selection-v1")
    return getattr(value, "version", "settlement-selection-v1")


VersionedSelections = Annotated[
    Annotated[SettlementSelectionInput, Tag("settlement-selection-v1")]
    | Annotated[SettlementSelectionV2, Tag("settlement-selection-v2")],
    Discriminator(selection_version),
]

WIRE_VERSION = "account-report-inputs-wire-v2"
