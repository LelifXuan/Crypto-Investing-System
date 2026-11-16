"""Pure gross-position replay with exact rational basis and versioned output.

Fraction is used internally because weighted averages and inverse entry rates
usually repeat in decimal. Rounded display prices are never fed back into the
book. Decimal rendering is explicit, isolated and independent of caller context.
"""

import json
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
from itertools import groupby
from typing import Literal

from app.domain.execution.contracts import (
    Execution,
    InstrumentTerms,
    OpeningBasis,
    Valuation,
    exact,
    utc,
)

VERSION = "gross-net-position-v2-candidate"


@dataclass(frozen=True)
class ExactAmount:
    numerator: int
    denominator: int
    decimal: str

    @classmethod
    def of(cls, value: Fraction):
        # A fresh Context also isolates traps/Emax/Emin. Copying the caller's
        # context can raise Inexact on a valid repeating entry price.
        with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
            rendered = format(Decimal(value.numerator) / Decimal(value.denominator), "f")
        return cls(value.numerator, value.denominator, rendered)


@dataclass(frozen=True)
class LotState:
    lot_id: str
    signed_quantity: ExactAmount
    entry_rate: ExactAmount


@dataclass(frozen=True)
class PositionResult:
    formula_version: str
    cost_method: str
    basis_id: str
    account_id: str
    instrument_id: str
    instrument_spec_id: str
    payoff: str
    multiplier: ExactAmount
    settlement_currency: str
    period_start: datetime
    basis_known_at: datetime
    as_of: datetime
    known_as_of: datetime
    signed_quantity: ExactAmount
    entry_price: ExactAmount | None
    realized_gross: ExactAmount
    unrealized_gross: ExactAmount | None
    mark_id: str | None
    mark_at: datetime | None
    mark_known_at: datetime | None
    fill_keys: tuple[tuple[str, str, str], ...]
    lots: tuple[LotState, ...]
    coverage: tuple[str, ...]
    rounding: str = "50 significant decimal digits; ROUND_HALF_EVEN; exact rational authoritative"


def _rate(terms, price):
    value = Fraction(price)
    return 1 / value if terms.payoff == "INVERSE" else value


def _known_executions(terms, opening, fills, as_of, known_as_of):
    # Validate the entire supplied scope, even when a fact is not yet known.
    by_key = {}
    for fill in fills:
        if not isinstance(fill, Execution):
            raise ValueError("ledger_execution_required")
        if fill.spec_id != terms.spec_id or fill.account_id != opening.account_id:
            raise ValueError("ledger_execution_scope_mismatch")
        previous = by_key.get(fill.key)
        if previous is not None and previous != fill:
            raise ValueError("ledger_fill_identity_conflict")
        by_key[fill.key] = fill
    visible = [
        fill
        for fill in by_key.values()
        if fill.known_at <= known_as_of and fill.executed_at <= as_of
    ]
    if any(fill.executed_at <= opening.effective_at for fill in visible):
        raise ValueError("ledger_fill_overlaps_opening_basis")
    visible.sort(key=lambda x: x.executed_at)
    ordered = []
    for _, group in groupby(visible, key=lambda x: x.executed_at):
        group = list(group)
        if len(group) > 1:
            orders = [x.order_at_timestamp for x in group]
            if None in orders or len(set(orders)) != len(orders):
                raise ValueError("ledger_same_time_order_unknown")
            group.sort(key=lambda x: x.order_at_timestamp)
        ordered.extend(group)
    return ordered


@dataclass(frozen=True)
class RealizationStep:
    fill_key: tuple[str, str, str]
    executed_at: datetime
    known_at: datetime
    closed_quantity: ExactAmount
    realized_gross: ExactAmount


@dataclass(frozen=True)
class RealizationTrace:
    formula_version: str
    position_formula_version: str
    cost_method: str
    basis_id: str
    account_id: str
    specification: InstrumentTerms
    period_start: datetime
    basis_known_at: datetime
    as_of: datetime
    known_as_of: datetime
    steps: tuple[RealizationStep, ...]
    realized_gross: ExactAmount
    fill_keys: tuple[tuple[str, str, str], ...]


def _validated_scope(terms, opening, fills, as_of, known_as_of, method):
    utc(as_of)
    known_as_of = as_of if known_as_of is None else known_as_of
    utc(known_as_of)
    if known_as_of < as_of:
        raise ValueError("ledger_knowledge_cutoff_precedes_valuation")
    if not isinstance(terms, InstrumentTerms):
        raise ValueError("ledger_terms_required")
    if not isinstance(opening, OpeningBasis):
        raise ValueError("ledger_opening_basis_required")
    if (
        opening.spec_id != terms.spec_id
        or opening.known_at > known_as_of
        or opening.effective_at > as_of
    ):
        raise ValueError("ledger_opening_basis_unavailable")
    if method not in {"AVG_COST", "FIFO"}:
        raise ValueError("ledger_cost_method_unsupported")
    executions = _known_executions(terms, opening, fills, as_of, known_as_of)
    return known_as_of, executions


def _replay_lots(terms, opening, executions, method, *, emit_steps=False):
    # Internal lots are (provenance ID, signed units, rate). For an inverse
    # contract rate means reciprocal entry price, and PnL sign is inverted.
    lots = deque(
        (x.lot_id, Fraction(x.signed_quantity), _rate(terms, x.entry_price)) for x in opening.lots
    )
    if terms.payoff == "SPOT" and any(q < 0 for _, q, _ in lots):
        raise ValueError("ledger_spot_borrow_basis_required")
    multiplier = exact(terms.multiplier, positive=True)
    payoff_sign = -1 if terms.payoff == "INVERSE" else 1
    realized = Fraction(0)
    steps = []
    quantity = sum((q for _, q, _ in lots), Fraction(0))
    for fill in executions:
        before = realized
        closed_units = Fraction(0) if emit_steps else None
        remaining = Fraction(fill.signed_quantity)
        rate = _rate(terms, fill.price)
        if terms.payoff == "SPOT" and quantity + remaining < 0:
            raise ValueError("ledger_spot_borrow_basis_required")
        if method == "AVG_COST" and lots:
            average = sum((abs(q) * r for _, q, r in lots), Fraction(0)) / abs(quantity)
            lots = deque([("average-basis", quantity, average)])
        while remaining and lots and (remaining > 0) != (lots[0][1] > 0):
            lot_id, q, entry = lots[0]
            closed = min(abs(q), abs(remaining))
            if emit_steps:
                closed_units += closed
            direction = 1 if q > 0 else -1
            realized += direction * closed * multiplier * (rate - entry) * payoff_sign
            q -= direction * closed
            remaining += direction * closed
            if q:
                lots[0] = lot_id, q, entry
            else:
                lots.popleft()
        if remaining:
            lots.append(("execution:" + json.dumps(fill.key), remaining, rate))
        quantity += Fraction(fill.signed_quantity)
        if emit_steps and closed_units:
            steps.append(
                RealizationStep(
                    fill.key,
                    fill.executed_at,
                    fill.known_at,
                    ExactAmount.of(closed_units),
                    ExactAmount.of(realized - before),
                )
            )
    return lots, realized, tuple(steps)


def replay_position(
    terms: InstrumentTerms,
    opening: OpeningBasis | None,
    fills: tuple[Execution, ...],
    *,
    as_of: datetime,
    known_as_of: datetime | None = None,
    method: Literal["AVG_COST", "FIFO"],
    mark: Valuation | None = None,
) -> PositionResult:
    known_as_of, executions = _validated_scope(terms, opening, fills, as_of, known_as_of, method)
    lots, realized, _ = _replay_lots(terms, opening, executions, method)
    multiplier = exact(terms.multiplier, positive=True)
    payoff_sign = -1 if terms.payoff == "INVERSE" else 1
    quantity = sum((q for _, q, _ in lots), Fraction(0))
    average = (
        sum((abs(q) * r for _, q, r in lots), Fraction(0)) / abs(quantity) if quantity else None
    )
    entry_price = 1 / average if average is not None and terms.payoff == "INVERSE" else average
    coverage = ["gross_position_only", "costs_and_wallet_not_evaluated"]
    unrealized = None
    if mark is not None:
        if not isinstance(mark, Valuation) or mark.spec_id != terms.spec_id:
            raise ValueError("ledger_mark_scope_mismatch")
        if mark.known_at > known_as_of:
            raise ValueError("ledger_mark_not_yet_known")
        if mark.price_at > as_of:
            raise ValueError("ledger_mark_after_valuation")
        latest = executions[-1].executed_at if executions else opening.effective_at
        if mark.price_at < latest:
            raise ValueError("ledger_mark_precedes_position")
        unrealized = sum(
            (q * multiplier * (_rate(terms, mark.price) - r) * payoff_sign for _, q, r in lots),
            Fraction(0),
        )
    elif quantity == 0:
        unrealized = Fraction(0)
    else:
        coverage.append("valuation_missing")
    return PositionResult(
        formula_version=VERSION,
        cost_method=method,
        basis_id=opening.basis_id,
        account_id=opening.account_id,
        instrument_id=terms.instrument_id,
        instrument_spec_id=terms.spec_id,
        payoff=terms.payoff,
        multiplier=ExactAmount.of(multiplier),
        settlement_currency=terms.settlement_currency,
        period_start=opening.effective_at,
        basis_known_at=opening.known_at,
        as_of=as_of,
        known_as_of=known_as_of,
        signed_quantity=ExactAmount.of(quantity),
        entry_price=ExactAmount.of(entry_price) if entry_price is not None else None,
        realized_gross=ExactAmount.of(realized),
        unrealized_gross=ExactAmount.of(unrealized) if unrealized is not None else None,
        mark_id=mark.mark_id if mark else None,
        mark_at=mark.price_at if mark else None,
        mark_known_at=mark.known_at if mark else None,
        fill_keys=tuple(x.key for x in executions),
        lots=tuple(LotState(i, ExactAmount.of(q), ExactAmount.of(r)) for i, q, r in lots),
        coverage=tuple(coverage),
    )


def replay_realizations(terms, opening, fills, *, as_of, known_as_of=None, method):
    known_as_of, executions = _validated_scope(terms, opening, fills, as_of, known_as_of, method)
    _, realized, steps = _replay_lots(terms, opening, executions, method, emit_steps=True)
    return RealizationTrace(
        "gross-realization-events-v1-candidate",
        VERSION,
        method,
        opening.basis_id,
        opening.account_id,
        terms,
        opening.effective_at,
        opening.known_at,
        as_of,
        known_as_of,
        steps,
        ExactAmount.of(realized),
        tuple(x.key for x in executions),
    )
