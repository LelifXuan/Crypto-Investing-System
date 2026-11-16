"""Candidate classification inputs, never a second set of wallet cash events."""

from datetime import datetime
from typing import Literal

from pydantic import Field, StrictBool, model_validator

from app.domain.execution.contracts import utc
from app.schemas.execution_import import ExactInput, Identifier, LedgerDTO, StatementReference


class SettlementComponentInput(LedgerDTO):
    component_id: Identifier
    wallet_delta: ExactInput
    evidence: StatementReference


class SettlementAllocationInput(LedgerDTO):
    allocation_id: Identifier
    component_id: Identifier | None = None
    purpose: Literal[
        "DERIVATIVE_REALIZED",
        "VARIATION_MARGIN",
        "SPOT_BASE_PRINCIPAL",
        "SPOT_QUOTE_PRINCIPAL",
        "FEE_COMPONENT",
        "FUNDING_COMPONENT",
        "NON_TRADING_ADJUSTMENT",
        "OTHER",
    ]
    # Same signed native convention as the existing immutable cash event.
    wallet_delta: ExactInput
    spec_id: Identifier | None = None
    fill_fact_ids: tuple[Identifier, ...] = Field(default=(), max_length=1000)
    evidence: StatementReference

    @model_validator(mode="after")
    def attribution_contract(self):
        if len(self.fill_fact_ids) != len(set(self.fill_fact_ids)):
            raise ValueError("settlement_duplicate_fill_reference")
        if self.purpose in {"OTHER", "NON_TRADING_ADJUSTMENT"}:
            if self.spec_id is not None or self.fill_fact_ids:
                raise ValueError("settlement_unresolved_scope_inapplicable")
        elif self.purpose in {"FEE_COMPONENT", "FUNDING_COMPONENT"}:
            if self.fill_fact_ids and self.spec_id is None:
                raise ValueError("settlement_spec_reference_required")
        elif self.spec_id is None:
            raise ValueError("settlement_spec_reference_required")
        elif self.purpose != "VARIATION_MARGIN" and not self.fill_fact_ids:
            raise ValueError("settlement_fill_reference_required")
        if self.purpose.startswith("SPOT_") and len(self.fill_fact_ids) != 1:
            raise ValueError("settlement_spot_single_fill_reference_required")
        return self


class SettlementGroupInput(LedgerDTO):
    cash_fact_id: Identifier
    mode: Literal["ATOMIC", "NETTED_COMPONENTS"]
    components_complete: StrictBool
    components: tuple[SettlementComponentInput, ...] = Field(default=(), max_length=1000)
    allocations: tuple[SettlementAllocationInput, ...] = Field(max_length=1000)
    evidence: StatementReference

    @model_validator(mode="after")
    def component_contract(self):
        if self.mode == "ATOMIC":
            if self.components or not self.components_complete:
                raise ValueError("settlement_atomic_component_shape_invalid")
            if any(row.component_id is not None for row in self.allocations):
                raise ValueError("settlement_atomic_component_reference_inapplicable")
        else:
            ids = [row.component_id for row in self.components]
            if len(ids) != len(set(ids)):
                raise ValueError("settlement_duplicate_component_identity")
            if self.components_complete and not ids:
                raise ValueError("settlement_complete_components_required")
            if any(row.component_id not in ids for row in self.allocations):
                raise ValueError("settlement_component_reference_missing")
        return self


class SettlementSelectionInput(LedgerDTO):
    selection_id: Identifier
    account_id: Identifier
    source: Identifier
    from_exclusive: datetime
    through_inclusive: datetime
    groups: tuple[SettlementGroupInput, ...] = Field(max_length=1000)

    @model_validator(mode="after")
    def selection_contract(self):
        utc(self.from_exclusive)
        utc(self.through_inclusive)
        if self.from_exclusive > self.through_inclusive:
            raise ValueError("settlement_interval_reversed")
        facts = [group.cash_fact_id for group in self.groups]
        if len(facts) != len(set(facts)):
            raise ValueError("settlement_group_selection_ambiguous")
        allocations = [row.allocation_id for group in self.groups for row in group.allocations]
        if len(allocations) != len(set(allocations)):
            raise ValueError("settlement_duplicate_allocation_identity")
        if sum(len(group.components) for group in self.groups) > 5000 or len(allocations) > 10000:
            raise ValueError("settlement_request_budget_exceeded")
        if (
            sum(len(row.fill_fact_ids) for group in self.groups for row in group.allocations)
            > 50000
        ):
            raise ValueError("settlement_reference_budget_exceeded")
        return self
