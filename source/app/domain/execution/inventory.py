"""Spot inventory replay including actual base-currency fee events.

This is a distinct cost-book projection, never a synthetic exchange fill or a
second wallet debit. Fee fair value, cost disposal and trade realization remain
separate. All amounts here are native base units or the spot quote currency.
"""

import json
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from itertools import groupby

from app.domain.execution.cash_contracts import MoneyEvent
from app.domain.execution.contracts import (
    Execution,
    InstrumentTerms,
    OpeningBasis,
    Valuation,
    exact,
    identity,
    utc,
)
from app.domain.execution.positions import ExactAmount, _known_executions

VERSION = "spot-base-fee-inventory-v2-candidate"


@dataclass(frozen=True)
class InventoryFee:
    event: MoneyEvent
    valuation: Valuation
    order_at_timestamp: int | None = None

    def __post_init__(self):
        if not isinstance(self.event, MoneyEvent) or self.event.kind != "FEE":
            raise ValueError("inventory_actual_fee_event_required")
        if not isinstance(self.valuation, Valuation):
            raise ValueError("inventory_fee_valuation_required")
        if self.order_at_timestamp is not None and (
            type(self.order_at_timestamp) is not int or self.order_at_timestamp < 0
        ):
            raise ValueError("inventory_order_invalid")


@dataclass(frozen=True)
class AllocatedSettlementFee:
    """Checked component reference, never a second cash event or wallet debit."""

    event: MoneyEvent
    cash_fact_id: str
    selection_id: str
    allocation_id: str
    signed_base_delta: Decimal
    valuation: Valuation
    order_at_timestamp: int | None = None

    def __post_init__(self):
        if not isinstance(self.event, MoneyEvent) or self.event.kind != "SETTLEMENT":
            raise ValueError("inventory_actual_settlement_event_required")
        for value in (self.cash_fact_id, self.selection_id, self.allocation_id):
            identity(value)
        exact(self.signed_base_delta)
        if not isinstance(self.valuation, Valuation):
            raise ValueError("inventory_fee_valuation_required")
        if self.order_at_timestamp is not None and (
            type(self.order_at_timestamp) is not int or self.order_at_timestamp < 0
        ):
            raise ValueError("inventory_order_invalid")


@dataclass(frozen=True)
class ConsumedLot:
    lot_id: str
    quantity: ExactAmount
    carrying_cost_quote: ExactAmount


@dataclass(frozen=True)
class InventoryFeeStep:
    event_key: tuple[str, str, str]
    effective_at: datetime
    known_at: datetime
    signed_base_delta: ExactAmount
    fee_expense_quote: ExactAmount
    disposed_cost_quote: ExactAmount
    disposal_gain_quote: ExactAmount
    valuation_id: str
    valuation_at: datetime
    valuation_known_at: datetime
    consumed_lots: tuple[ConsumedLot, ...]
    source_event_kind: str
    cash_fact_id: str | None
    selection_id: str | None
    allocation_id: str | None


@dataclass(frozen=True)
class InventoryResult:
    formula_version: str
    account_id: str
    spec_id: str
    cost_method: str
    basis_id: str
    as_of: datetime
    known_as_of: datetime
    base_currency: str
    quote_currency: str
    inventory_quantity: ExactAmount
    inventory_cost_quote: ExactAmount
    trade_realized_quote: ExactAmount
    fee_disposal_gain_quote: ExactAmount
    fee_expense_quote: ExactAmount
    unrealized_quote: ExactAmount | None
    net_inventory_pnl_quote: ExactAmount | None
    fee_steps: tuple[InventoryFeeStep, ...]
    lots: tuple[ConsumedLot, ...]
    fill_keys: tuple[tuple[str, str, str], ...]
    valuation_id: str | None
    valuation_at: datetime | None
    valuation_known_at: datetime | None
    maximum_mark_age_seconds: int
    pnl_scope: str = "selected_cost_basis_to_as_of_not_period_pnl"
    # Reconciliation/source completeness are not invented by pure replay.
    required_next_checks: tuple[str, ...] = (
        "coverage",
        "fee_source_overlap",
        "shared_base_inventory_scope",
        "wallet_reconciliation",
        "settlement_reconciliation",
        "fx",
        "account_report",
    )


def replay_spot_inventory(
    terms,
    opening,
    fills,
    fees,
    *,
    as_of,
    known_as_of=None,
    method,
    mark=None,
    maximum_mark_age_seconds=300,
):
    utc(as_of)
    known_as_of = as_of if known_as_of is None else known_as_of
    utc(known_as_of)
    if known_as_of < as_of:
        raise ValueError("inventory_knowledge_precedes_valuation")
    if not isinstance(terms, InstrumentTerms) or terms.payoff != "SPOT":
        raise ValueError("inventory_spot_terms_required")
    if not isinstance(opening, OpeningBasis) or opening.spec_id != terms.spec_id:
        raise ValueError("inventory_opening_required")
    if opening.known_at > known_as_of or opening.effective_at > as_of:
        raise ValueError("inventory_opening_not_available")
    if any(lot.signed_quantity < 0 for lot in opening.lots):
        raise ValueError("inventory_borrow_protocol_required")
    if method not in {"AVG_COST", "FIFO"}:
        raise ValueError("inventory_cost_method_invalid")
    if type(maximum_mark_age_seconds) is not int or not 0 <= maximum_mark_age_seconds <= 604800:
        raise ValueError("inventory_mark_age_policy_invalid")
    fills, fees = tuple(fills), tuple(fees)
    if max(len(fills), len(fees)) > 100000:
        raise ValueError("inventory_replay_input_bound_exceeded")
    executions = _known_executions(terms, opening, fills, as_of, known_as_of)
    unique_fees = {}
    for fee in fees:
        if not isinstance(fee, (InventoryFee, AllocatedSettlementFee)):
            raise ValueError("inventory_fee_contract_required")
        event = fee.event
        if event.account_id != opening.account_id or event.currency != terms.base_currency:
            raise ValueError("inventory_fee_scope_mismatch")
        key = event.key, fee.allocation_id if isinstance(fee, AllocatedSettlementFee) else None
        old = unique_fees.get(key)
        if old is not None and old != fee:
            raise ValueError("inventory_fee_identity_conflict")
        unique_fees[key] = fee
    visible_fees = [
        fee
        for fee in unique_fees.values()
        if fee.event.known_at <= known_as_of and fee.event.effective_at <= as_of
    ]
    if any(fee.event.effective_at <= opening.effective_at for fee in visible_fees):
        raise ValueError("inventory_fee_overlaps_opening")
    # Equal-time cost operations are not commutative. Explicit venue/import
    # ordering is mandatory; lexical IDs or import sequence cannot supply it.
    movements = [(fill.executed_at, fill.order_at_timestamp, fill) for fill in executions] + [
        (fee.event.effective_at, fee.order_at_timestamp, fee) for fee in visible_fees
    ]
    movements.sort(key=lambda item: item[0])
    ordered = []
    for _, grouped in groupby(movements, key=lambda item: item[0]):
        grouped = list(grouped)
        if len(grouped) > 1:
            orders = [item[1] for item in grouped]
            if None in orders or len(set(orders)) != len(orders):
                raise ValueError("inventory_same_time_order_unknown")
            grouped.sort(key=lambda item: item[1])
        ordered.extend(grouped)
    lots = deque(
        (lot.lot_id, Fraction(lot.signed_quantity), Fraction(lot.entry_price))
        for lot in opening.lots
    )
    realized, disposal_gain, expenses = Fraction(0), Fraction(0), Fraction(0)
    steps = []

    def require_mark(value, clock):
        if not isinstance(value, Valuation) or value.spec_id != terms.spec_id:
            raise ValueError("inventory_mark_scope_mismatch")
        if value.known_at > known_as_of:
            raise ValueError("inventory_mark_not_yet_known")
        age = clock - value.price_at
        if age.total_seconds() < 0:
            raise ValueError("inventory_mark_after_event")
        if age.total_seconds() > maximum_mark_age_seconds:
            raise ValueError("inventory_mark_stale")
        return Fraction(value.price)

    def consume(quantity):
        nonlocal lots
        available = sum((lot[1] for lot in lots), Fraction(0))
        if quantity > available:
            raise ValueError("inventory_insufficient_unborrowed_units")
        if method == "AVG_COST" and available:
            average = sum((q * p for _, q, p in lots), Fraction(0)) / available
            lots = deque([("average-basis", available, average)])
        taken, cost = [], Fraction(0)
        while quantity:
            lot_id, q, price = lots.popleft()
            used = min(q, quantity)
            cost += used * price
            taken.append(ConsumedLot(lot_id, ExactAmount.of(used), ExactAmount.of(used * price)))
            if used < q:
                lots.appendleft((lot_id, q - used, price))
            quantity -= used
        return cost, tuple(taken)

    for clock, _, movement in ordered:
        if isinstance(movement, Execution):
            q, price = Fraction(movement.signed_quantity), Fraction(movement.price)
            if q > 0:
                lots.append(("execution:" + json.dumps(movement.key), q, price))
            else:
                cost, _ = consume(-q)
                realized += -q * price - cost
            continue
        fee, event = movement, movement.event
        q = Fraction(
            fee.signed_base_delta if isinstance(fee, AllocatedSettlementFee) else event.wallet_delta
        )
        price = require_mark(fee.valuation, clock)
        expense, disposed_cost, gain, consumed = -q * price, Fraction(0), Fraction(0), ()
        if q < 0:
            disposed_cost, consumed = consume(-q)
            gain = -q * price - disposed_cost
        elif q > 0:
            # Rebate acquisition is recognized at the selected fair value;
            # the negative fee expense is kept separate from future gains.
            origin = (
                (event.key, fee.allocation_id)
                if isinstance(fee, AllocatedSettlementFee)
                else event.key
            )
            lots.append(("fee-rebate:" + json.dumps(origin), q, price))
        expenses += expense
        disposal_gain += gain
        steps.append(
            InventoryFeeStep(
                event.key,
                clock,
                event.known_at,
                ExactAmount.of(q),
                ExactAmount.of(expense),
                ExactAmount.of(disposed_cost),
                ExactAmount.of(gain),
                fee.valuation.mark_id,
                fee.valuation.price_at,
                fee.valuation.known_at,
                consumed,
                event.kind,
                fee.cash_fact_id if isinstance(fee, AllocatedSettlementFee) else None,
                fee.selection_id if isinstance(fee, AllocatedSettlementFee) else None,
                fee.allocation_id if isinstance(fee, AllocatedSettlementFee) else None,
            )
        )
    quantity = sum((q for _, q, _ in lots), Fraction(0))
    carrying = sum((q * p for _, q, p in lots), Fraction(0))
    unrealized = Fraction(0) if not quantity else None
    if mark is not None:
        price = require_mark(mark, as_of)
        unrealized = quantity * price - carrying
    return InventoryResult(
        VERSION,
        opening.account_id,
        terms.spec_id,
        method,
        opening.basis_id,
        as_of,
        known_as_of,
        terms.base_currency,
        terms.quote_currency,
        ExactAmount.of(quantity),
        ExactAmount.of(carrying),
        ExactAmount.of(realized),
        ExactAmount.of(disposal_gain),
        ExactAmount.of(expenses),
        ExactAmount.of(unrealized) if unrealized is not None else None,
        ExactAmount.of(realized + disposal_gain - expenses + unrealized)
        if unrealized is not None
        else None,
        tuple(steps),
        tuple(ConsumedLot(i, ExactAmount.of(q), ExactAmount.of(q * p)) for i, q, p in lots),
        tuple(fill.key for fill in executions),
        mark.mark_id if mark is not None else None,
        mark.price_at if mark is not None else None,
        mark.known_at if mark is not None else None,
        maximum_mark_age_seconds,
    )
