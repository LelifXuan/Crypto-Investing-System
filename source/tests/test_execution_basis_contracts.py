"""Synthetic declared openings; never copies or reclassifies actual statements."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.execution_basis import BasisImport, StoredBasis

NOW = datetime(2026, 10, 25, tzinfo=UTC)
SPEC = dict(
    spec_id="btc-linear-v1",
    instrument_id="btc-usdt-perp",
    payoff="LINEAR",
    base_currency="BTC",
    quote_currency="USDT",
    settlement_currency="USDT",
    multiplier="0.01",
)


def wallet(**changes):
    fact = dict(
        kind="WALLET_OPENING",
        source="synthetic",
        account_id="a",
        basis_id="b",
        effective_at=NOW,
        balances=[],
        complete_currency_set=True,
    )
    fact.update(changes)
    return fact


def position(**changes):
    fact = dict(
        kind="POSITION_OPENING",
        source="synthetic",
        account_id="a",
        basis_id="b",
        effective_at=NOW,
        specification=SPEC,
        lots=[
            dict(lot_id="z-first", signed_quantity="1", entry_price="80000"),
            dict(lot_id="a-second", signed_quantity="2", entry_price="81000"),
        ],
    )
    fact.update(changes)
    return fact


def coverage(**changes):
    fact = dict(
        kind="COVERAGE_DECLARATION",
        source="synthetic",
        account_id="a",
        coverage_id="c",
        stream="FILLS",
        spec_id="btc-linear-v1",
        from_exclusive=NOW,
        through_inclusive=NOW + timedelta(days=1),
    )
    fact.update(changes)
    return fact


def command(fact):
    return BasisImport.model_validate(
        dict(
            request_id=str(uuid4()),
            fact=fact,
            evidence=dict(document_sha256="a" * 64, row_reference="synthetic-row-1"),
        )
    )


def test_empty_wallet_requires_explicit_complete_currency_claim():
    complete = command(wallet()).fact.domain(NOW + timedelta(seconds=1))
    partial = command(wallet(complete_currency_set=False)).fact.domain(NOW)
    assert complete.balances == partial.balances == ()
    assert complete.complete_currency_set is True and partial.complete_currency_set is False
    missing = wallet()
    del missing["complete_currency_set"]
    with pytest.raises(ValidationError):
        command(missing)


def test_unknown_position_is_not_implicitly_flat_and_fifo_order_is_kept():
    fact = command(position()).fact
    basis = fact.domain(NOW)
    assert [lot.lot_id for lot in basis.lots] == ["z-first", "a-second"]
    assert command(position(lots=[])).fact.domain(NOW).lots == ()
    missing = position()
    del missing["lots"]
    with pytest.raises(ValidationError):
        command(missing)


def test_negative_native_balances_and_exact_tail_survive_low_decimal_context():
    rows = [
        dict(currency="BTC", amount="-0.000000000000000001"),
        dict(currency="USDT", amount="100.123456789012345678"),
    ]
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        fact = command(wallet(balances=rows)).fact.domain(NOW)
    assert fact.balances[0][1] == Decimal("-0.000000000000000001")
    assert fact.balances[1][1] == Decimal("100.123456789012345678")


@pytest.mark.parametrize("bad", [True, 1.1, "NaN", "Infinity", "0.0000000000000000001"])
def test_wallet_never_accepts_inexact_or_unstorable_amount(bad):
    with pytest.raises(ValidationError):
        command(wallet(balances=[dict(currency="USD", amount=bad)]))


@pytest.mark.parametrize("bad", [0, 1, "true", None])
def test_wallet_completeness_is_not_coerced(bad):
    with pytest.raises(ValidationError):
        command(wallet(complete_currency_set=bad))


@pytest.mark.parametrize(
    "lots",
    [
        [dict(lot_id="x", signed_quantity="0", entry_price="1")],
        [dict(lot_id="x", signed_quantity="1", entry_price="0")],
        [
            dict(lot_id="x", signed_quantity="1", entry_price="1"),
            dict(lot_id="x", signed_quantity="2", entry_price="2"),
        ],
        [
            dict(lot_id="x", signed_quantity="1", entry_price="1"),
            dict(lot_id="y", signed_quantity="-1", entry_price="2"),
        ],
    ],
)
def test_zero_duplicate_or_hedged_lots_cannot_be_net_opening(lots):
    with pytest.raises(ValidationError):
        command(position(lots=lots))


def test_spot_borrow_not_silently_supported_and_duplicate_currency_rejected():
    spec = dict(SPEC, payoff="SPOT", multiplier="1")
    with pytest.raises(ValidationError):
        command(
            position(
                specification=spec, lots=[dict(lot_id="s", signed_quantity="-1", entry_price="1")]
            )
        )
    with pytest.raises(ValidationError):
        command(
            wallet(balances=[dict(currency="BTC", amount="1"), dict(currency="BTC", amount="2")])
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"spec_id": None},
        {"currency": "USDT"},
        {"stream": "CASH", "currency": "USDT"},
        {"stream": "CASH", "spec_id": None},
        {"stream": "STATEMENT_ROWS"},
        {"through_inclusive": NOW - timedelta(seconds=1)},
        {"from_exclusive": NOW.replace(tzinfo=None)},
    ],
)
def test_coverage_cannot_cross_fill_cash_or_unknown_scope(changes):
    with pytest.raises(ValidationError):
        command(coverage(**changes))


def test_cash_and_fill_scopes_remain_different_declarations():
    fill = command(coverage()).fact
    cash = command(coverage(stream="CASH", spec_id=None, currency="USDT")).fact
    assert fill.spec_id == "btc-linear-v1" and fill.currency is None
    assert cash.currency == "USDT" and cash.spec_id is None


@pytest.mark.parametrize("factory", [wallet, position, coverage])
@pytest.mark.parametrize(
    "extra", [{"known_at": NOW}, {"recorded_by": "fake"}, {"source_validation": "verified"}]
)
def test_importer_cannot_choose_server_knowledge_actor_or_verification(factory, extra):
    fact = deepcopy(factory())
    fact.update(extra)
    with pytest.raises(ValidationError):
        command(fact)


@pytest.mark.parametrize("factory", [wallet, position, coverage])
def test_stored_clock_must_follow_effective_fact(factory):
    fact = command(factory()).fact
    row = dict(
        fact_id="f",
        sequence=1,
        fact=fact,
        recorded_by="server-actor",
        known_at=NOW - timedelta(seconds=1),
    )
    with pytest.raises(ValidationError):
        StoredBasis.model_validate(row)
    row["known_at"] = NOW + timedelta(days=2)
    assert StoredBasis.model_validate(row).source_validation == "importer_asserted"


def test_bounded_lot_and_currency_lists():
    with pytest.raises(ValidationError):
        command(
            position(
                lots=[
                    dict(lot_id=str(n), signed_quantity="1", entry_price="1") for n in range(1001)
                ]
            )
        )
    with pytest.raises(ValidationError):
        command(wallet(balances=[dict(currency=str(n), amount="1") for n in range(201)]))
