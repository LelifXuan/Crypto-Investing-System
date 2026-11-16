"""Retained v2 conventions determine economic amounts, not accounting choices."""

from dataclasses import asdict
from datetime import timedelta
from decimal import Inexact, localcontext
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from test_execution_account_boundaries import v2_declaration
from test_execution_report_contracts import EVIDENCE, NOW
from test_execution_settlement import SPEC

from app.domain.execution.contracts import Execution, InstrumentTerms
from app.domain.execution.positions import replay_position
from app.repositories.execution_basis import economic_values
from app.schemas.execution_basis import PositionOpeningInput
from app.schemas.execution_basis_api import PublishedBasis
from app.schemas.execution_import import StoredFill, body_hash
from app.schemas.execution_report_inputs import PublishedReportInput, ReportInputImport
from app.services.execution_close_claims import derive_economic_close_claims

END = NOW + timedelta(hours=1)
KNOWN = NOW + timedelta(days=1)


def amount(value):
    return Fraction(value.numerator, value.denominator)


def retained(fact, *, known_at=END):
    data = ReportInputImport(request_id=uuid4(), fact=fact, evidence=EVIDENCE)
    return PublishedReportInput(
        sequence=1,
        fact_id=fact["input_id"],
        fact=data.fact,
        economic_hash=body_hash(data.fact),
        known_at=known_at,
        recorded_by="actor",
        origin_request_id=data.request_id,
        origin_evidence=EVIDENCE,
    )


def context(
    *,
    payoff="LINEAR",
    lots=(),
    method="AVG_COST",
    rounding="EXACT",
    quantum=None,
    rounding_mode=None,
):
    spec = {
        **SPEC,
        "spec_id": "btc",
        "payoff": payoff,
        "settlement_currency": "BTC" if payoff == "INVERSE" else "USDT",
    }
    fact = PositionOpeningInput(
        kind="POSITION_OPENING",
        account_id="a",
        source="synthetic",
        basis_id="b",
        effective_at=NOW,
        specification=spec,
        lots=lots,
    )
    position = PublishedBasis(
        sequence=1,
        fact_id="position",
        fact=fact,
        known_at=NOW,
        economic_hash=body_hash(economic_values(fact)),
        recorded_by="actor",
        origin_request_id=uuid4(),
        origin_evidence=EVIDENCE,
    )
    data = v2_declaration()
    declaration = data["declarations"]
    declaration["claims_opening"]["claims"] = []
    declaration["economic_conventions"][0].update(
        economic_entry_method=method,
        settlement_rounding=rounding,
        settlement_quantum=quantum,
        rounding_mode=rounding_mode,
    )
    return retained(data), position


def fill(position, i, quantity, price, *, known_at=None, **changes):
    data = dict(
        source="synthetic",
        account_id="a",
        fill_id=str(i),
        executed_at=NOW + timedelta(seconds=i),
        signed_quantity=quantity,
        price=price,
    )
    data.update(changes)
    row = StoredFill(
        sequence=i,
        fact_id="fill-" + str(i),
        fill=data,
        specification=position.fact.specification,
        economic_hash="a" * 64,
        known_at=known_at or END,
    )
    return row.model_copy(
        update={"economic_hash": body_hash(dict(fill=row.fill, specification=row.specification))}
    )


def evaluate(declaration, position, fills=(), **changes):
    return derive_economic_close_claims(
        declaration,
        position,
        fills,
        **(dict(as_of=END, known_as_of=KNOWN) | changes),
    )


def test_position_legacy_oracle_is_the_exact_pre_refactor_source():
    path = Path(__file__).with_name("execution_positions_v2_oracle.py")
    assert (
        sha256(path.read_bytes()).hexdigest()
        == "1c728d3555a19c6f8f28924cc1741f08629cf8dbfa63e5ba8f4dc68056ef5564"
    )


@pytest.mark.parametrize("method,expected", [("AVG_COST", 100), ("FIFO", 150)])
def test_source_economic_method_is_explicit_and_separate_from_accounting_bridge(method, expected):
    lots = [
        dict(lot_id=str(i), signed_quantity="1", entry_price=price)
        for i, price in enumerate(["100", "200"])
    ]
    declaration, position = context(lots=lots, method=method)
    close = fill(position, 1, "-1", "250")
    result = evaluate(declaration, position, [close])
    assert result.economic_entry_method == method
    assert amount(result.claims[0].amount.economic_amount) == expected
    accounting = replay_position(
        InstrumentTerms(**position.fact.specification.model_dump()),
        position.fact.domain(NOW),
        (Execution(**close.fill.model_dump(), spec_id="btc", known_at=close.known_at),),
        as_of=END,
        known_as_of=KNOWN,
        method="FIFO",
    )
    assert amount(accounting.realized_gross) == 150
    assert "account_equity" in result.required_next_checks and result.selection_only
    assert not {"equity", "realized_pnl", "wallet_balance"} & asdict(result).keys()


@pytest.mark.parametrize("sign", [1, -1])
def test_inverse_source_quantum_removes_unpayable_tail_without_a_second_cash_flow(sign):
    declaration, position = context(
        payoff="INVERSE",
        rounding="PER_CLOSE_QUANTUM",
        quantum="0.00000001",
        rounding_mode="TOWARD_ZERO",
    )
    fills = [fill(position, 1, str(sign), "2"), fill(position, 2, str(-sign), "6")]
    result = evaluate(declaration, position, fills)
    close = result.claims[0]
    assert amount(close.amount.theoretical_gross) == Fraction(sign, 3)
    assert amount(close.amount.economic_amount) == Fraction(sign * 33333333, 100000000)
    assert amount(close.amount.rounding_adjustment) == -Fraction(sign, 300000000)
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Inexact] = True
        assert evaluate(declaration, position, fills) == result


def test_round_each_close_before_sum_instead_of_inventing_net_event_rounding():
    declaration, position = context(
        payoff="INVERSE",
        rounding="PER_CLOSE_QUANTUM",
        quantum="0.1",
        rounding_mode="TOWARD_ZERO",
    )
    fills = [
        fill(position, 1, "1", "2"),
        fill(position, 2, "-1", "6"),
        fill(position, 3, "1", "2"),
        fill(position, 4, "-1", "6"),
    ]
    result = evaluate(declaration, position, fills)
    assert sum((amount(c.amount.economic_amount) for c in result.claims), Fraction()) == Fraction(
        6, 10
    )
    assert sum((amount(c.amount.theoretical_gross) for c in result.claims), Fraction()) == Fraction(
        2, 3
    )


def test_prefix_before_claim_opening_affects_cost_but_is_not_accrued_twice():
    declaration, position = context()
    data = declaration.fact.model_dump()
    opening_at = NOW + timedelta(seconds=3)
    data["declarations"]["claims_opening"]["effective_at"] = opening_at
    data["declarations"]["universe"]["from_exclusive"] = opening_at
    declaration = retained(data)
    fills = [
        fill(position, 1, "2", "100"),
        fill(position, 2, "-1", "130"),
        fill(position, 4, "-1", "150"),
    ]
    result = evaluate(declaration, position, fills)
    assert result.replay_fill_fact_ids == tuple(row.fact_id for row in fills)
    assert len(result.claims) == 1 and result.claims[0].close_fact_id == "fill-4"
    assert amount(result.claims[0].amount.economic_amount) == 50


def test_reversal_claims_only_close_old_units_and_zero_profit_is_still_a_close():
    declaration, position = context()
    result = evaluate(
        declaration, position, [fill(position, 1, "2", "100"), fill(position, 2, "-3", "100")]
    )
    assert len(result.claims) == 1
    assert amount(result.claims[0].closed_quantity) == 2
    assert amount(result.claims[0].amount.economic_amount) == 0


@pytest.mark.parametrize("rule", ["UNKNOWN", "NET_EVENT_UNSUPPORTED"])
def test_unknown_source_rounding_fails_even_without_closes(rule):
    d, p = context(rounding=rule)
    with pytest.raises(ValueError, match="source_quantization_unknown_or_net_event"):
        evaluate(d, p)


def test_unknown_economic_entry_method_never_defaults_to_accounting_fifo():
    d, p = context(method="UNKNOWN")
    with pytest.raises(ValueError, match="source_entry_method_required"):
        evaluate(d, p)


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("v1", "v2_declaration"),
        ("corrupt_declaration", "v2_declaration"),
        ("corrupt_position", "position_corrupt"),
        ("wrong_position_id", "context_scope"),
        ("wrong_account", "context_scope"),
        ("prefix", "prefix_uncovered"),
        ("future_known", "context_not_yet_known"),
        ("vm", "realized_on_close"),
        ("spot", "realized_on_close"),
    ],
)
def test_retained_context_and_protocol_fail_closed(mutation, error):
    d, p = context(payoff="SPOT" if mutation == "spot" else "LINEAR")
    if mutation == "corrupt_declaration":
        d = d.model_copy(update={"economic_hash": "b" * 64})
    elif mutation == "corrupt_position":
        p = p.model_copy(update={"economic_hash": "b" * 64})
    elif mutation == "wrong_position_id":
        p = p.model_copy(update={"fact_id": "other"})
    elif mutation == "future_known":
        d = d.model_copy(update={"known_at": KNOWN + timedelta(seconds=1)})
    elif mutation in {"v1", "vm", "prefix"}:
        data = d.fact.model_dump()
        if mutation == "v1":
            for name in ("version", "economic_conventions", "claims_opening"):
                del data["declarations"][name]
        elif mutation == "vm":
            data["declarations"]["valuation_policies"][0]["settlement_mode"] = "VARIATION_SETTLED"
            data["declarations"]["economic_conventions"][0]["economic_entry_method"] = "UNKNOWN"
        else:
            data["declarations"]["economic_conventions"][0]["from_inclusive"] = NOW + timedelta(
                seconds=1
            )
            data["declarations"]["universe"]["from_exclusive"] = NOW + timedelta(seconds=2)
        d = retained(data)
    elif mutation == "wrong_account":
        data = p.fact.model_dump()
        data["account_id"] = "other"
        fact = PositionOpeningInput.model_validate(data)
        p = p.model_copy(update={"fact": fact, "economic_hash": body_hash(economic_values(fact))})
    with pytest.raises(ValueError, match=error):
        evaluate(d, p)


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("raw", "retained_fill"),
        ("hash", "fill_corrupt"),
        ("source", "fill_scope"),
        ("account", "fill_scope"),
        ("duplicate", "duplicate_fill"),
    ],
)
def test_fill_identity_source_and_integrity_are_not_optional(mutation, error):
    d, p = context()
    row = fill(p, 1, "1", "100")
    if mutation == "raw":
        values = [row.model_dump()]
    elif mutation == "hash":
        values = [row.model_copy(update={"economic_hash": "b" * 64})]
    elif mutation == "source":
        values = [fill(p, 1, "1", "100", source="other")]
    elif mutation == "account":
        values = [fill(p, 1, "1", "100", account_id="other")]
    else:
        values = [row, row]
    with pytest.raises(ValueError, match=error):
        evaluate(d, p, values)


def test_prefix_knowledge_and_chain_identity_include_late_imported_prior_fills():
    d, p = context()
    prior_known = END + timedelta(hours=2)
    fills = [fill(p, 1, "2", "100", known_at=prior_known), fill(p, 2, "-1", "130")]
    result = evaluate(d, p, fills)
    assert result.claims[0].known_at == prior_known
    assert evaluate(d, p, list(reversed(fills))) == result
    # With the old buy not yet known this is a short opening, not a close.
    assert not evaluate(d, p, fills, known_as_of=END).claims
    later = fill(p, 3, "1", "170", known_at=KNOWN + timedelta(hours=1))
    assert evaluate(d, p, [*fills, later]) == result
    revised_prefix = [fill(p, 1, "2", "101", known_at=prior_known), fills[1]]
    changed = evaluate(d, p, revised_prefix)
    assert changed.claims[0].claim_id != result.claims[0].claim_id
    assert changed.input_hash != result.input_hash


def test_invalid_cutoffs_are_rejected_without_a_result():
    d, p = context()
    with pytest.raises(ValueError, match="cutoffs_invalid"):
        evaluate(d, p, known_as_of=NOW)
