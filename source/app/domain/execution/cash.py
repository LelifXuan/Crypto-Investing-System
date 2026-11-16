"""Exact native movements and coverage-aware wallet projection, not account PnL.

Known cash deltas are additive, so same-time events do not need fabricated order.
No cross-currency total, FX assumption, account equity or source-coverage proof is
invented. Coverage is an explicit upstream declaration, never inferred from the
last listed event. Spot fees in base currency affect wallet inventory here but
do not silently revise the separate gross position-cost book.
"""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from app.domain.execution.cash_contracts import CashCoverage, MoneyEvent, WalletOpening
from app.domain.execution.contracts import identity, utc
from app.domain.execution.positions import ExactAmount


@dataclass(frozen=True)
class NativeCashState:
    currency: str
    known_wallet_change: ExactAmount
    fee_expense: ExactAmount
    funding_income: ExactAmount
    external_transfer_change: ExactAmount
    unclassified_transfer_change: ExactAmount
    balance_from_known_events: ExactAmount | None
    balance_is_complete: bool


@dataclass(frozen=True)
class CashProjection:
    formula_version: str
    account_id: str
    as_of: datetime
    known_as_of: datetime
    opening_basis_id: str | None
    coverage_id: str | None
    native: tuple[NativeCashState, ...]
    event_keys: tuple[tuple[str, str, str], ...]
    issues: tuple[str, ...]


def project_cash(
    account_id, events, *, as_of: datetime, known_as_of=None, opening=None, coverage=None
):
    identity(account_id)
    utc(as_of)
    known_as_of = as_of if known_as_of is None else known_as_of
    utc(known_as_of)
    if known_as_of < as_of:
        raise ValueError("cash_knowledge_cutoff_precedes_valuation")
    if opening is not None and not isinstance(opening, WalletOpening):
        raise ValueError("cash_opening_contract_required")
    if coverage is not None and not isinstance(coverage, CashCoverage):
        raise ValueError("cash_coverage_contract_required")
    if opening is not None and opening.account_id != account_id:
        raise ValueError("cash_opening_account_mismatch")
    if coverage is not None and coverage.account_id != account_id:
        raise ValueError("cash_coverage_account_mismatch")
    by_key = {}
    for event in events:
        if not isinstance(event, MoneyEvent):
            raise ValueError("cash_actual_money_event_required")
        if event.account_id != account_id:
            raise ValueError("cash_event_account_mismatch")
        if event.key in by_key and by_key[event.key] != event:
            raise ValueError("cash_event_identity_conflict")
        by_key[event.key] = event
    known = sorted(
        (
            item
            for item in by_key.values()
            if item.known_at <= known_as_of and item.effective_at <= as_of
        ),
        key=lambda item: (item.effective_at, item.key),
    )
    # Sorting equal-time audit IDs changes only presentation, not additive math.
    available_opening = (
        opening
        if (
            opening is not None
            and opening.known_at <= known_as_of
            and opening.effective_at <= as_of
        )
        else None
    )
    if available_opening and any(x.effective_at <= available_opening.effective_at for x in known):
        raise ValueError("cash_event_overlaps_opening")
    available_coverage = (
        coverage if coverage is not None and coverage.known_at <= known_as_of else None
    )
    complete = bool(
        available_opening
        and available_coverage
        and available_coverage.complete_from <= available_opening.effective_at
        and available_coverage.complete_through >= as_of
    )
    opening_balances = dict(available_opening.balances) if available_opening else {}
    currencies = set(opening_balances) | {event.currency for event in known}
    native = []
    issues = ["native_wallet_only_no_account_equity_or_pnl"]
    if not available_opening:
        issues.append("opening_balance_unavailable")
    if not complete:
        issues.append("cash_event_coverage_incomplete")
    if any(event.kind == "TRANSFER" and event.transfer_scope == "UNKNOWN" for event in known):
        issues.append("transfer_attribution_unknown")
    for currency in sorted(currencies):
        selected = [event for event in known if event.currency == currency]

        def total(predicate, selected=selected):
            return sum((Fraction(x.wallet_delta) for x in selected if predicate(x)), Fraction(0))

        change = total(lambda _: True)
        basis = opening_balances.get(currency)
        if basis is None and available_opening and available_opening.complete_currency_set:
            basis = Fraction(0)
        projected = Fraction(basis) + change if basis is not None else None
        native.append(
            NativeCashState(
                currency=currency,
                known_wallet_change=ExactAmount.of(change),
                fee_expense=ExactAmount.of(-total(lambda x: x.kind == "FEE")),
                funding_income=ExactAmount.of(total(lambda x: x.kind == "FUNDING")),
                external_transfer_change=ExactAmount.of(
                    total(lambda x: x.kind == "TRANSFER" and x.transfer_scope == "EXTERNAL")
                ),
                unclassified_transfer_change=ExactAmount.of(
                    total(lambda x: x.kind == "TRANSFER" and x.transfer_scope == "UNKNOWN")
                ),
                balance_from_known_events=ExactAmount.of(projected)
                if projected is not None
                else None,
                balance_is_complete=complete and projected is not None,
            )
        )
    return CashProjection(
        formula_version="native-cash-movements-v1-candidate",
        account_id=account_id,
        as_of=as_of,
        known_as_of=known_as_of,
        opening_basis_id=available_opening.basis_id if available_opening else None,
        coverage_id=available_coverage.coverage_id if available_coverage else None,
        native=tuple(native),
        event_keys=tuple(x.key for x in known),
        issues=tuple(issues),
    )
