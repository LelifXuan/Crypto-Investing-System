"""Native wallet facts, distinct from reported strategy statement observations."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from app.domain.execution.contracts import exact, identity, utc


@dataclass(frozen=True)
class MoneyEvent:
    source: str
    account_id: str
    event_id: str
    kind: Literal["FEE", "FUNDING", "TRANSFER", "SETTLEMENT"]
    currency: str
    # Positive increases native wallet; negative debits it. This is never the
    # ambiguous positive/negative "fee" value of a source statement column.
    wallet_delta: Decimal
    effective_at: datetime
    known_at: datetime
    transfer_scope: Literal["EXTERNAL", "INTERNAL", "UNKNOWN"] | None = None

    def __post_init__(self):
        for value in (self.source, self.account_id, self.event_id, self.currency):
            identity(value)
        exact(self.wallet_delta)
        utc(self.effective_at)
        utc(self.known_at)
        if self.effective_at > self.known_at:
            raise ValueError("cash_knowledge_before_event")
        if self.kind not in {"FEE", "FUNDING", "TRANSFER", "SETTLEMENT"}:
            raise ValueError("cash_event_kind_unsupported")
        if self.kind == "TRANSFER":
            if self.transfer_scope not in {"EXTERNAL", "INTERNAL", "UNKNOWN"}:
                raise ValueError("cash_transfer_scope_required")
        elif self.transfer_scope is not None:
            raise ValueError("cash_transfer_scope_inapplicable")

    @property
    def key(self):
        return self.source, self.account_id, self.event_id


@dataclass(frozen=True)
class WalletOpening:
    basis_id: str
    account_id: str
    effective_at: datetime
    known_at: datetime
    balances: tuple[tuple[str, Decimal], ...]
    complete_currency_set: bool

    def __post_init__(self):
        identity(self.basis_id)
        identity(self.account_id)
        utc(self.effective_at)
        utc(self.known_at)
        if self.known_at < self.effective_at or type(self.complete_currency_set) is not bool:
            raise ValueError("cash_opening_invalid")
        if not isinstance(self.balances, tuple):
            raise ValueError("cash_opening_balances_invalid")
        for pair in self.balances:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ValueError("cash_opening_balances_invalid")
            currency, amount = pair
            identity(currency)
            exact(amount)
        if len({currency for currency, _ in self.balances}) != len(self.balances):
            raise ValueError("cash_opening_duplicate_currency")


@dataclass(frozen=True)
class CashCoverage:
    coverage_id: str
    account_id: str
    complete_from: datetime
    complete_through: datetime
    known_at: datetime

    def __post_init__(self):
        identity(self.coverage_id)
        identity(self.account_id)
        for stamp in (self.complete_from, self.complete_through, self.known_at):
            utc(stamp)
        if not self.complete_from <= self.complete_through <= self.known_at:
            raise ValueError("cash_coverage_clocks_invalid")
