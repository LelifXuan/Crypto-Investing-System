from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import permutations

import pytest

from app.domain.execution.cash import project_cash
from app.domain.execution.cash_contracts import CashCoverage, MoneyEvent, WalletOpening

T = datetime(2026, 10, 24, tzinfo=UTC)
CUTOFF = T + timedelta(hours=1)


def event(i, kind, amount, currency="USDT", **kwargs):
    stamp = T + timedelta(seconds=i)
    return MoneyEvent("venue", "a", str(i), kind, currency, Decimal(amount), stamp, stamp, **kwargs)


def opening(complete=True):
    return WalletOpening("opening", "a", T, T, (("USDT", Decimal("1000")),), complete)


def coverage():
    return CashCoverage("coverage", "a", T, CUTOFF, CUTOFF)


def value(amount):
    return None if amount is None else Fraction(amount.numerator, amount.denominator)


def test_actual_cash_changes_and_attribution_do_not_double_deduct_fees():
    events = (
        event(1, "FEE", "-1"),
        event(2, "FUNDING", "-2"),
        event(3, "SETTLEMENT", "10"),
        event(4, "TRANSFER", "100", transfer_scope="EXTERNAL"),
    )
    result = project_cash("a", events, as_of=CUTOFF, opening=opening(), coverage=coverage())
    row = result.native[0]
    assert value(row.known_wallet_change) == 107
    assert value(row.balance_from_known_events) == 1107 and row.balance_is_complete
    assert value(row.fee_expense) == 1 and value(row.funding_income) == -2
    assert value(row.external_transfer_change) == 100
    assert "native_wallet_only_no_account_equity_or_pnl" in result.issues


def test_missing_opening_preserves_known_movements_without_inventing_balance():
    row = project_cash("a", (event(1, "FEE", "-1"),), as_of=CUTOFF).native[0]
    assert value(row.known_wallet_change) == -1 and value(row.fee_expense) == 1
    assert row.balance_from_known_events is None and not row.balance_is_complete


@pytest.mark.parametrize("known_currency_set", [True, False])
def test_third_token_fee_and_complete_opening_currency_set(known_currency_set):
    result = project_cash(
        "a",
        (event(1, "FEE", "-0.001", currency="BNB"),),
        as_of=CUTOFF,
        opening=opening(known_currency_set),
        coverage=coverage(),
    )
    bnb = next(row for row in result.native if row.currency == "BNB")
    assert value(bnb.fee_expense) == Fraction(1, 1000)
    assert value(bnb.balance_from_known_events) == (
        Fraction(-1, 1000) if known_currency_set else None
    )
    assert bnb.balance_is_complete is known_currency_set
    assert len(result.native) == 2  # no synthetic cross-currency total


def test_base_currency_spot_fee_changes_native_wallet_inventory():
    basis = WalletOpening("spot", "a", T, T, (("BTC", Decimal("1")),), True)
    row = project_cash(
        "a",
        (event(1, "FEE", "-0.0001", currency="BTC"),),
        as_of=CUTOFF,
        opening=basis,
        coverage=coverage(),
    ).native[0]
    assert value(row.balance_from_known_events) == Fraction(9999, 10000)
    assert value(row.fee_expense) == Fraction(1, 10000)


def test_rebate_and_funding_income_preserve_signed_native_amounts():
    row = project_cash(
        "a",
        (event(1, "FEE", "0.05"), event(2, "FUNDING", "1.25")),
        as_of=CUTOFF,
        opening=opening(),
        coverage=coverage(),
    ).native[0]
    assert value(row.fee_expense) == Fraction(-1, 20)
    assert value(row.funding_income) == Fraction(5, 4)
    assert value(row.balance_from_known_events) == Fraction(10013, 10)


@pytest.mark.parametrize(
    "change",
    [
        dict(complete_through=T),
        dict(complete_from=T + timedelta(seconds=1)),
        dict(known_at=CUTOFF + timedelta(seconds=1)),
    ],
)
def test_missing_or_stale_coverage_cannot_claim_actual_complete_balance(change):
    result = project_cash(
        "a",
        (event(1, "FEE", "-1"),),
        as_of=CUTOFF,
        opening=opening(),
        coverage=replace(coverage(), **change),
    )
    assert value(result.native[0].balance_from_known_events) == 999
    assert not result.native[0].balance_is_complete
    assert "cash_event_coverage_incomplete" in result.issues


def test_report_time_and_knowledge_time_are_distinct_for_later_reconciliation():
    late = replace(event(1, "FUNDING", "2"), known_at=CUTOFF + timedelta(seconds=10))
    later_coverage = replace(coverage(), known_at=late.known_at)
    pit = project_cash("a", (late,), as_of=CUTOFF, opening=opening(), coverage=later_coverage)
    reconciled = project_cash(
        "a",
        (late,),
        as_of=CUTOFF,
        known_as_of=late.known_at,
        opening=opening(),
        coverage=later_coverage,
    )
    assert pit.event_keys == () and not pit.native[0].balance_is_complete
    assert value(reconciled.native[0].balance_from_known_events) == 1002
    assert reconciled.native[0].balance_is_complete
    assert reconciled.as_of == CUTOFF and reconciled.known_as_of == late.known_at
    # A fact for a later financial period is still excluded even when known.
    future = event(5000, "FUNDING", "100")
    result = project_cash("a", (future,), as_of=CUTOFF, known_as_of=future.known_at)
    assert result.native == ()


def test_unknown_transfer_attribution_remains_separate_from_external_flows():
    unknown = event(1, "TRANSFER", "100", transfer_scope="UNKNOWN")
    result = project_cash("a", (unknown,), as_of=CUTOFF)
    assert "transfer_attribution_unknown" in result.issues
    assert value(result.native[0].external_transfer_change) == 0
    assert value(result.native[0].unclassified_transfer_change) == 100


def test_exact_duplicate_and_conflicting_event_identity():
    first = event(1, "FEE", "-1")
    assert project_cash("a", (first, first), as_of=CUTOFF) == project_cash(
        "a", (first,), as_of=CUTOFF
    )
    with pytest.raises(ValueError, match="event_identity_conflict"):
        project_cash("a", (first, replace(first, wallet_delta=Decimal("-2"))), as_of=CUTOFF)


def test_additive_same_time_events_need_no_fabricated_execution_order():
    items = (
        event(1, "FEE", "-1"),
        replace(event(2, "FUNDING", "2"), effective_at=T + timedelta(seconds=1)),
    )
    expected = project_cash("a", items, as_of=CUTOFF)
    for permutation in permutations(items):
        assert project_cash("a", permutation, as_of=CUTOFF) == expected


def test_scope_opening_overlap_and_reported_observation_cannot_be_money_fact():
    with pytest.raises(ValueError, match="event_account_mismatch"):
        project_cash("other", (event(1, "FEE", "-1"),), as_of=CUTOFF)
    with pytest.raises(ValueError, match="overlaps_opening"):
        project_cash(
            "a", (replace(event(1, "FEE", "-1"), effective_at=T),), as_of=CUTOFF, opening=opening()
        )
    with pytest.raises(ValueError, match="actual_money_event_required"):
        project_cash("a", ({"balance_change_reported": "10"},), as_of=CUTOFF)


@pytest.mark.parametrize(
    "changes",
    [
        dict(wallet_delta=1.0),
        dict(currency=""),
        dict(kind="SIMULATED"),
        dict(kind="TRANSFER"),
        dict(transfer_scope="EXTERNAL"),
        dict(known_at=T),
        dict(effective_at=T.replace(tzinfo=None)),
    ],
)
def test_money_event_validation(changes):
    with pytest.raises(ValueError):
        replace(event(1, "FEE", "-1"), **changes)


def test_opening_nested_balances_cannot_mutate_after_validation():
    with pytest.raises(ValueError, match="opening_balances_invalid"):
        replace(opening(), balances=(["USDT", Decimal("100")],))
