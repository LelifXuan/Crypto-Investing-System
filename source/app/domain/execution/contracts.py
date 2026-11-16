"""Candidate execution-position contracts, separate from research allocation.

This first kernel covers gross net-position accounting only. Wallet movements,
fees, funding, FX, slippage attribution and account equity require their own
facts; none is inferred to be zero here. No persistence or order execution.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Literal


def utc(value: datetime) -> None:
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError("ledger_utc_required")


def exact(value: Decimal, *, positive: bool = False) -> Fraction:
    """Validate NUMERIC(38,18) inputs without context-dependent rounding."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("ledger_decimal_required")
    if max(value.adjusted() + 1, 0) > 20 or -value.as_tuple().exponent > 18:
        raise ValueError("ledger_decimal_storage_precision")
    if positive and value <= 0:
        raise ValueError("ledger_positive_required")
    return Fraction(value)


def identity(value: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError("ledger_identity_invalid")


@dataclass(frozen=True)
class InstrumentTerms:
    spec_id: str
    instrument_id: str
    payoff: Literal["SPOT", "LINEAR", "INVERSE"]
    base_currency: str
    quote_currency: str
    settlement_currency: str
    multiplier: Decimal
    position_mode: Literal["NET"] = "NET"

    def __post_init__(self):
        for value in (
            self.spec_id,
            self.instrument_id,
            self.base_currency,
            self.quote_currency,
            self.settlement_currency,
        ):
            identity(value)
        if self.payoff not in {"SPOT", "LINEAR", "INVERSE"} or self.position_mode != "NET":
            raise ValueError("ledger_payoff_or_position_mode_unsupported")
        exact(self.multiplier, positive=True)
        if self.base_currency == self.quote_currency:
            raise ValueError("ledger_currency_pair_invalid")
        expected = self.base_currency if self.payoff == "INVERSE" else self.quote_currency
        if self.settlement_currency != expected:
            raise ValueError("ledger_settlement_convention_mismatch")
        if self.payoff == "SPOT" and self.multiplier != 1:
            raise ValueError("ledger_spot_multiplier_invalid")


@dataclass(frozen=True)
class Execution:
    source: str
    account_id: str
    fill_id: str
    spec_id: str
    executed_at: datetime
    known_at: datetime
    signed_quantity: Decimal
    price: Decimal
    # Must come from an explicit execution ordering contract, never a UUID sort.
    order_at_timestamp: int | None = None

    def __post_init__(self):
        for value in (self.source, self.account_id, self.fill_id, self.spec_id):
            identity(value)
        utc(self.executed_at)
        utc(self.known_at)
        if self.known_at < self.executed_at:
            raise ValueError("ledger_knowledge_before_execution")
        if exact(self.signed_quantity) == 0:
            raise ValueError("ledger_zero_quantity")
        exact(self.price, positive=True)
        order = self.order_at_timestamp
        if order is not None and (type(order) is not int or order < 0):
            raise ValueError("ledger_execution_order_invalid")

    @property
    def key(self):
        return self.source, self.account_id, self.fill_id


@dataclass(frozen=True)
class OpeningLot:
    lot_id: str
    signed_quantity: Decimal
    entry_price: Decimal

    def __post_init__(self):
        identity(self.lot_id)
        if exact(self.signed_quantity) == 0:
            raise ValueError("ledger_zero_opening_lot")
        exact(self.entry_price, positive=True)


@dataclass(frozen=True)
class OpeningBasis:
    basis_id: str
    account_id: str
    spec_id: str
    effective_at: datetime
    known_at: datetime
    # Explicit empty tuple means known flat. Missing basis never means flat.
    # Tuple order is the documented FIFO order for carried-in lots.
    lots: tuple[OpeningLot, ...]

    def __post_init__(self):
        for value in (self.basis_id, self.account_id, self.spec_id):
            identity(value)
        utc(self.effective_at)
        utc(self.known_at)
        if self.known_at < self.effective_at:
            raise ValueError("ledger_opening_knowledge_invalid")
        if not isinstance(self.lots, tuple) or not all(
            isinstance(x, OpeningLot) for x in self.lots
        ):
            raise ValueError("ledger_opening_lots_invalid")
        signs = {lot.signed_quantity > 0 for lot in self.lots}
        if len(signs) > 1 or len({x.lot_id for x in self.lots}) != len(self.lots):
            raise ValueError("ledger_opening_net_lots_invalid")


@dataclass(frozen=True)
class Valuation:
    mark_id: str
    spec_id: str
    price_at: datetime
    known_at: datetime
    price: Decimal

    def __post_init__(self):
        identity(self.mark_id)
        identity(self.spec_id)
        utc(self.price_at)
        utc(self.known_at)
        if self.known_at < self.price_at:
            raise ValueError("ledger_mark_knowledge_invalid")
        exact(self.price, positive=True)
