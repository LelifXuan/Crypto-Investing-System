"""Bind inventory fee instructions to independently checked settlement rows."""

from app.domain.execution.contracts import InstrumentTerms
from app.domain.execution.inventory import AllocatedSettlementFee
from app.schemas.execution_import import canonical
from app.schemas.execution_settlement import SettlementSelectionInput
from app.services.execution_settlement import reconcile_settlements


def settlement_inventory_fees(
    terms,
    selection,
    *,
    accepted_at,
    recorded_by,
    known_as_of,
    cash_events,
    fills=(),
    positions=(),
    valuations,
    orders=None,
):
    if not isinstance(terms, InstrumentTerms) or terms.payoff != "SPOT":
        raise ValueError("inventory_spot_terms_required")
    if not isinstance(selection, SettlementSelectionInput):
        raise ValueError("settlement_selection_dto_required")
    selection = SettlementSelectionInput.model_validate(
        canonical(selection.model_dump(warnings=False))
    )
    cash_events, fills, positions = tuple(cash_events), tuple(fills), tuple(positions)
    result = reconcile_settlements(
        selection,
        accepted_at=accepted_at,
        recorded_by=recorded_by,
        known_as_of=known_as_of,
        cash_events=cash_events,
        fills=fills,
        positions=positions,
    )
    if not result.selected_amounts_reconciled:
        raise ValueError("inventory_settlement_selection_unreconciled")
    rows = {row.fact_id: row for row in cash_events}
    # Bound metadata scans to once per selected inventory, not once per fee.
    visible = [
        fill.specification
        for fill in fills
        if fill.known_at <= known_as_of and fill.specification.spec_id == terms.spec_id
    ] + [
        row.fact.specification
        for row in positions
        if row.known_at <= known_as_of and row.fact.specification.spec_id == terms.spec_id
    ]
    matching_terms = bool(visible) and all(
        InstrumentTerms(**spec.model_dump()) == terms for spec in visible
    )
    selected = []
    for group in selection.groups:
        row = rows[group.cash_fact_id]
        if row.event.currency != terms.base_currency:
            continue
        for allocation in group.allocations:
            if allocation.purpose != "FEE_COMPONENT":
                continue
            if allocation.spec_id != terms.spec_id:
                raise ValueError("inventory_settlement_fee_scope_required")
            if not matching_terms:
                raise ValueError("inventory_settlement_specification_mismatch")
            selected.append((row, allocation))
    required = {allocation.allocation_id for _, allocation in selected}
    orders = {} if orders is None else dict(orders)
    valuations = dict(valuations)
    if set(valuations) != required or not set(orders) <= required:
        raise ValueError("inventory_settlement_fee_valuation_selection_mismatch")
    return tuple(
        AllocatedSettlementFee(
            row.event.domain(row.known_at),
            row.fact_id,
            selection.selection_id,
            allocation.allocation_id,
            allocation.wallet_delta,
            valuations[allocation.allocation_id],
            orders.get(allocation.allocation_id),
        )
        for row, allocation in selected
    )
