"""Source-total equity and period results, independent financial counterexamples."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Inexact, localcontext
from fractions import Fraction
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.repositories.execution_basis import economic_values
from app.schemas.execution_basis import WalletOpeningInput
from app.schemas.execution_basis_api import PublishedBasis
from app.schemas.execution_cash import CashEventInput, StoredCashEvent
from app.schemas.execution_equity import ReportedEquityPeriodSelection
from app.schemas.execution_import import body_hash
from app.schemas.execution_report_inputs import PublishedReportInput, ReportInputImport
from app.services.execution_equity import (
    equity_result_values,
    evaluate_reported_equity,
    evaluate_reported_equity_period,
)

START = datetime(2026, 10, 25, tzinfo=UTC)
END = START + timedelta(hours=1)
KNOWN = END + timedelta(days=2)
EVIDENCE = dict(document_sha256="a" * 64, row_reference="synthetic-equity")


def published(fact, **changes):
    request = ReportInputImport(request_id=uuid4(), fact=fact, evidence=EVIDENCE)
    values = dict(
        sequence=1,
        fact_id=fact["input_id"],
        fact=request.fact,
        economic_hash=body_hash(request.fact),
        known_at=KNOWN,
        recorded_by="actor",
        origin_request_id=request.request_id,
        origin_evidence=EVIDENCE,
    )
    values.update(changes)
    return PublishedReportInput(**values)


def wallet(ref="start", at=START, balances=None, **changes):
    fact = WalletOpeningInput(
        kind="WALLET_OPENING",
        source="synthetic",
        account_id="a",
        basis_id=ref,
        effective_at=at,
        balances=[
            dict(currency=c, amount=v)
            for c, v in ({"USD": "1000"} if balances is None else balances).items()
        ],
        complete_currency_set=True,
    )
    values = dict(
        sequence=1,
        fact_id=ref,
        fact=fact,
        economic_hash=body_hash(economic_values(fact)),
        known_at=KNOWN,
        recorded_by="actor",
        origin_request_id=uuid4(),
        origin_evidence=EVIDENCE,
    )
    values.update(changes)
    return PublishedBasis(**values)


def declaration(w, *, semantics=None, scope=None, **changes):
    universe = dict(
        declaration_id="decl-" + w.fact_id,
        account_id="a",
        source="assertion",
        from_exclusive=START,
        through_inclusive=END,
        spec_ids=[],
        currencies=[item.currency for item in w.fact.balances],
        positions_complete=True,
        currencies_complete=True,
        evidence=EVIDENCE,
    )
    meaning = dict(
        wallet_fact_id=w.fact_id,
        account_id="a",
        source="assertion",
        balance_scope="REPORTED_EQUITY",
        includes_reserved_collateral=True,
        liability_scope="NET_INCLUDED",
        liabilities_complete=True,
        evidence=EVIDENCE,
    )
    universe.update(scope or {})
    meaning.update(semantics or {})
    return published(
        dict(
            kind="ACCOUNT_DECLARATION",
            account_id="a",
            source="assertion",
            input_id=universe["declaration_id"],
            declarations=dict(
                universe=universe,
                wallet_semantics=meaning,
                valuation_policies=[],
            ),
        ),
        **changes,
    )


def quote(ref="fx", *, currency="USDT", at=START, rate="0.99", **changes):
    fact = dict(
        kind="FX_QUOTE",
        account_id="a",
        source="synthetic-fx",
        input_id=ref,
        currency=currency,
        reporting_currency="USD",
        price_at=at,
        reporting_units_per_native=rate,
    )
    fact.update(changes)
    return published(fact)


def point(w=None, d=None, quotes=(), **changes):
    w = w or wallet()
    values = dict(
        account_id="a",
        as_of=w.fact.effective_at,
        known_as_of=KNOWN,
        reporting_currency="USD",
        maximum_quote_age=timedelta(minutes=5),
    )
    values.update(changes)
    return evaluate_reported_equity(w, d or declaration(w), quotes, **values)


def cash(
    ref="cash",
    *,
    kind="TRANSFER",
    scope="EXTERNAL",
    amount="100",
    currency="USD",
    at=None,
    source="synthetic",
    **changes,
):
    event = CashEventInput(
        source=source,
        account_id="a",
        event_id=ref,
        kind=kind,
        currency=currency,
        wallet_delta=amount,
        effective_at=at or START + timedelta(minutes=30),
        transfer_scope=scope if kind == "TRANSFER" else None,
    )
    values = dict(
        fact_id=ref,
        sequence=1,
        event=event,
        known_at=KNOWN,
        recorded_by="actor",
        economic_hash=body_hash(event),
    )
    values.update(changes)
    return StoredCashEvent(**values)


def coverage(currency="USD", source="synthetic", start=START, end=END, **changes):
    from app.schemas.execution_basis import CoverageInput

    fact = CoverageInput(
        kind="COVERAGE_DECLARATION",
        source=source,
        account_id="a",
        coverage_id=f"coverage-{currency}-{source}",
        stream="CASH",
        currency=currency,
        from_exclusive=start,
        through_inclusive=end,
    )
    values = dict(
        sequence=1,
        fact_id=fact.coverage_id,
        fact=fact,
        economic_hash=body_hash(economic_values(fact)),
        known_at=KNOWN,
        recorded_by="actor",
        origin_request_id=uuid4(),
        origin_evidence=EVIDENCE,
    )
    values.update(changes)
    return PublishedBasis(**values)


def period_inputs(
    *,
    start=None,
    end=None,
    start_decl=None,
    end_decl=None,
    events=(),
    start_fx=(),
    end_fx=(),
    flow_fx=None,
    claims=None,
    sources=None,
):
    start, end = start or wallet(), end or wallet("end", END)
    start_decl, end_decl = start_decl or declaration(start), end_decl or declaration(end)
    flow_fx = flow_fx or {}
    claims = (coverage(),) if claims is None else claims
    rows = [
        start_decl,
        end_decl,
        *start_fx,
        *end_fx,
        *(row for quotes in flow_fx.values() for row in quotes),
    ]
    inputs = {row.fact_id: row for row in rows}
    selection = ReportedEquityPeriodSelection(
        account_id="a",
        period_start=START,
        period_end=END,
        known_as_of=KNOWN,
        reporting_currency="USD",
        maximum_quote_age_seconds=300,
        start=dict(
            wallet_fact_id=start.fact_id,
            declaration_fact_id=start_decl.fact_id,
            fx_fact_ids=[row.fact_id for row in start_fx],
        ),
        end=dict(
            wallet_fact_id=end.fact_id,
            declaration_fact_id=end_decl.fact_id,
            fx_fact_ids=[row.fact_id for row in end_fx],
        ),
        cash_sources=sources
        if sources is not None
        else [dict(currency="USD", sources=["synthetic"])],
        coverage_fact_ids=[row.fact_id for row in claims],
        flow_quotes=[
            dict(cash_fact_id=ref, fx_fact_ids=[row.fact_id for row in quotes])
            for ref, quotes in flow_fx.items()
        ],
    )
    return selection, dict(
        start_wallet=start,
        end_wallet=end,
        report_inputs=tuple(inputs.values()),
        coverage_claims=claims,
        cash_events=events,
    )


def period(**kwargs):
    selection, values = period_inputs(**kwargs)
    return evaluate_reported_equity_period(selection, **values)


def number(amount):
    return Fraction(amount.numerator, amount.denominator)


def test_declared_source_equity_is_an_independent_known_total_not_cash_plus_pnl():
    result = point()
    assert number(result.equity) == 1000 and result.issues == ()
    assert result.method == "SOURCE_REPORTED_EQUITY"
    assert result.source_validation == "importer_asserted"
    assert result.wallet_known_at == result.declaration_known_at == KNOWN
    assert len(result.selection_hash) == 64


@pytest.mark.parametrize(
    "scope", ["AVAILABLE_ONLY", "TOTAL_WALLET_EXCLUDING_UNREALIZED", "UNKNOWN"]
)
def test_other_balance_meanings_never_convert_into_equity(scope):
    w = wallet()
    result = point(w, declaration(w, semantics=dict(balance_scope=scope)))
    assert result.equity is result.conversion is None
    assert "equity_source_scope_not_reported_equity" in result.issues


@pytest.mark.parametrize(
    "meaning,scope,issue",
    [
        (dict(includes_reserved_collateral=False), {}, "equity_reserved_collateral_not_included"),
        (dict(liability_scope="UNKNOWN"), {}, "equity_liabilities_not_fully_included"),
        (dict(liabilities_complete=False), {}, "equity_liabilities_not_fully_included"),
        ({}, dict(positions_complete=False), "equity_account_scope_incomplete"),
        ({}, dict(currencies_complete=False), "equity_account_scope_incomplete"),
        ({}, dict(currencies=["USD", "BTC"]), "equity_currency_set_mismatch"),
        (
            {},
            dict(from_exclusive=START + timedelta(seconds=1)),
            "equity_snapshot_outside_declared_scope",
        ),
    ],
)
def test_scope_claims_cannot_be_inferred(meaning, scope, issue):
    w = wallet()
    result = point(w, declaration(w, semantics=meaning, scope=scope))
    assert result.equity is result.conversion is None and issue in result.issues


def test_source_equity_requires_net_included_liabilities_and_never_subtracts_them_twice():
    w = wallet(balances={"USD": "-50"})
    assert number(point(w).equity) == -50
    d = declaration(
        w,
        semantics=dict(liability_scope="SEPARATE", liabilities=[dict(currency="USD", amount="20")]),
    )
    assert point(w, d).equity is None


def test_endpoint_time_and_first_knowledge_are_enforced():
    assert point(as_of=START + timedelta(seconds=1)).equity is None
    assert point(known_as_of=KNOWN - timedelta(seconds=1)).equity is None
    with pytest.raises(ValueError, match="knowledge_precedes"):
        point(known_as_of=START - timedelta(seconds=1))


def test_currency_set_is_explicit_even_for_zero_balances_and_no_stablecoin_peg():
    w = wallet(balances={"USD": "100", "USDT": "0"})
    result = point(w)
    assert result.equity is None
    assert number(result.conversion.known_converted_subtotal) == 100
    assert "USDT:fx_quote_missing" in result.issues
    assert number(point(w, quotes=[quote()]).equity) == 100


@pytest.mark.parametrize(
    "mode,issue",
    [
        ("stale", "fx_quote_stale"),
        ("future", "fx_quote_after_valuation"),
        ("late", "fx_quote_not_yet_known"),
    ],
)
def test_fx_uses_the_snapshot_clock_and_original_knowledge(mode, issue):
    q = quote(
        at=START - timedelta(minutes=6)
        if mode == "stale"
        else START + timedelta(seconds=1)
        if mode == "future"
        else START
    )
    if mode == "late":
        q = q.model_copy(update=dict(known_at=KNOWN + timedelta(seconds=1)))
    result = point(wallet(balances={"USDT": "100"}), quotes=[q])
    assert result.equity is None and "USDT:" + issue in result.issues


def test_forged_hash_and_cross_account_quotes_are_rejected():
    with pytest.raises(ValueError, match="persisted_input_corrupt"):
        point(quotes=[quote().model_copy(update=dict(economic_hash="f" * 64))])
    with pytest.raises(ValueError, match="quote_scope"):
        point(quotes=[quote(account_id="b")])
    w = wallet().model_copy(update=dict(economic_hash="f" * 64))
    with pytest.raises(ValueError, match="persisted_basis_corrupt"):
        point(w)


def test_exact_fx_and_period_math_ignore_callers_decimal_precision():
    w = wallet(balances={"USDT": "0.000000000000000001"})
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        result = point(w, quotes=[quote(rate="0.999999999999999999")])
        pnl = period(end=wallet("end", END, {"USD": "1000.000000000000000001"}))
    assert number(result.equity) == Fraction(999999999999999999, 10**36)
    assert number(pnl.period_pnl) == Fraction(1, 10**18)


@pytest.mark.parametrize(
    "end,flow,pnl", [("1500", "500", 0), ("600", "-400", 0), ("1500", "400", 100)]
)
def test_deposits_and_withdrawals_are_not_account_profit(end, flow, pnl):
    result = period(end=wallet("end", END, {"USD": end}), events=[cash(amount=flow)])
    assert number(result.period_pnl) == pnl
    assert number(result.external_net_flow) == Fraction(flow)
    assert result.issues == () and result.publication_status == "calculated_not_published"
    values = equity_result_values(result)
    assert all(
        values[key] is None
        for key in (
            "realized_pnl",
            "unrealized_pnl",
            "fees",
            "funding",
            "slippage_cost",
            "unrealized_change",
        )
    )


def test_no_cash_rows_requires_coverage_and_does_not_mean_missing_attribution_is_zero():
    assert number(period().period_pnl) == 0
    missing = period(claims=[])
    assert missing.external_net_flow is missing.period_pnl is None
    assert number(missing.equity) == 1000
    assert "equity_cash_coverage_incomplete:USD" in missing.issues


def test_received_prior_claim_is_not_new_profit_when_source_equity_already_included_it():
    result = period(events=[cash(kind="SETTLEMENT", amount="100")])
    partial = period(events=[cash(kind="SETTLEMENT", amount="40")])
    assert number(result.period_pnl) == number(partial.period_pnl) == 0
    # This mode does not invent a claim ledger or claim that a residual is zero.
    assert result.realized_pnl is None


def test_carried_unrealized_gain_is_not_all_attributed_to_new_period():
    result = period(start=wallet(balances={"USD": "150"}), end=wallet("end", END, {"USD": "160"}))
    assert number(result.period_pnl) == 10  # cost 100 would realize 60; not period gain
    assert result.realized_pnl is result.unrealized_change is None


def test_included_fees_funding_and_internal_transfers_do_not_get_debited_again():
    result = period(
        end=wallet("end", END, {"USD": "995"}),
        events=[
            cash("fee", kind="FEE", amount="-2"),
            cash("funding", kind="FUNDING", amount="-3"),
            cash("internal", scope="INTERNAL", amount="500"),
        ],
    )
    assert number(result.period_pnl) == -5 and number(result.external_net_flow) == 0


def test_external_flows_use_event_time_fx_instead_of_endpoint_fx():
    event_time = START + timedelta(minutes=30)
    result = period(
        start=wallet(balances={"USDT": "1000"}),
        end=wallet("end", END, {"USDT": "1500"}),
        start_fx=[quote("start-fx", rate="1")],
        end_fx=[quote("end-fx", at=END, rate="1.1")],
        events=[cash(currency="USDT", amount="500", at=event_time)],
        flow_fx={"cash": [quote("flow-fx", at=event_time, rate="0.9")]},
        claims=[coverage("USDT")],
        sources=[dict(currency="USDT", sources=["synthetic"])],
    )
    assert number(result.equity) == 1650
    assert number(result.external_net_flow) == 450
    assert number(result.period_pnl) == 200


def test_unknown_transfer_even_zero_does_not_become_zero_external_flow():
    result = period(events=[cash(scope="UNKNOWN", amount="0")])
    assert result.period_pnl is result.external_net_flow is None
    assert number(result.equity) == 1000


@pytest.mark.parametrize(
    "claims,sources,events,issue",
    [
        (
            [coverage(start=START + timedelta(seconds=1))],
            None,
            (),
            "equity_cash_coverage_incomplete:USD",
        ),
        (
            [coverage(known_at=KNOWN + timedelta(seconds=1))],
            None,
            (),
            "equity_cash_coverage_incomplete:USD",
        ),
        (
            [coverage(), coverage(source="other")],
            [dict(currency="USD", sources=["synthetic", "other"])],
            (),
            "equity_cash_source_overlap_unresolved:USD",
        ),
        ([coverage()], None, [cash(source="other")], "equity_cash_event_outside_source_scope:cash"),
    ],
)
def test_coverage_and_source_overlap_never_silently_become_complete(claims, sources, events, issue):
    result = period(claims=claims, sources=sources, events=events)
    assert result.period_pnl is result.external_net_flow is None and issue in result.issues


def test_cash_first_knowledge_half_open_interval_and_integrity():
    for row in (
        cash(at=START),
        cash(at=END + timedelta(seconds=1)),
        cash(known_at=KNOWN + timedelta(seconds=1)),
    ):
        with pytest.raises(ValueError, match="cash_selection_scope"):
            period(events=[row])
    assert number(period(events=[cash(at=END)]).external_net_flow) == 100
    with pytest.raises(ValueError, match="persisted_cash_corrupt"):
        period(events=[cash(economic_hash="f" * 64)])
    with pytest.raises(ValueError, match="cash_selection_duplicate"):
        period(events=[cash(), cash()])


def test_source_scope_and_coverage_are_independent_from_endpoint_equity():
    w = wallet("end", END)
    result = period(end=w, end_decl=declaration(w, scope=dict(from_exclusive=END)))
    assert number(result.equity) == 1000 and result.period_pnl is None
    assert "equity_period_currency_scope_incomplete" in result.issues


def test_repeated_calculation_is_identical_and_input_is_never_mutated():
    selection, values = period_inputs(events=[cash()])
    before = selection.model_dump_json()
    first = evaluate_reported_equity_period(selection, **values)
    assert equity_result_values(first) == equity_result_values(
        evaluate_reported_equity_period(selection, **values)
    )
    assert selection.model_dump_json() == before
    exported = json.loads(json.dumps(equity_result_values(first)))
    assert exported["start"]["conversion"]["maximum_quote_age"] == "PT5M"
    assert exported["period_pnl"]["decimal"] == "-100"


def test_explicit_empty_complete_account_is_distinct_from_an_unknown_currency_set():
    w = wallet(balances={})
    assert number(point(w).equity) == 0
    result = period(start=w, end=wallet("end", END, {}), claims=[], sources=[])
    assert number(result.period_pnl) == 0 and result.issues == ()


def test_both_endpoint_totals_and_flows_can_fail_independently():
    w = wallet()
    missing = period(
        start=w,
        start_decl=declaration(w, semantics=dict(balance_scope="UNKNOWN")),
        events=[cash(amount="50")],
    )
    assert missing.period_pnl is missing.equity_change is None
    assert number(missing.equity) == 1000 and number(missing.external_net_flow) == 50


def test_unknown_currency_universe_never_proves_zero_external_flows():
    w = wallet("end", END)
    result = period(end=w, end_decl=declaration(w, scope=dict(currencies_complete=False)))
    assert result.external_net_flow is result.period_pnl is None
    assert "equity_period_currency_scope_incomplete" in result.issues


def test_lost_start_currency_cannot_be_hidden_by_a_complete_closing_set():
    w = wallet(balances={"USD": "1000", "USDT": "0"})
    result = period(start=w, start_fx=[quote()])
    assert result.period_pnl is None
    assert "equity_period_currency_scope_incomplete" in result.issues


def test_flow_quote_must_reference_an_actual_visible_external_transfer():
    with pytest.raises(ValueError, match="flow_quote_selection_inapplicable"):
        period(flow_fx={"omitted-cash": []})


@pytest.mark.parametrize(
    "field", ["known_at", "recorded_by", "verified", "cash_events", "period_pnl"]
)
def test_no_client_authority_or_cash_prefix_in_the_selection(field):
    selection, _ = period_inputs()
    with pytest.raises(ValidationError):
        ReportedEquityPeriodSelection.model_validate({**selection.model_dump(), field: "forged"})


@pytest.mark.parametrize(
    "changes",
    [
        dict(maximum_quote_age_seconds=True),
        dict(known_as_of=START),
        dict(period_start=END),
        dict(equity="1000"),
    ],
)
def test_selection_accepts_references_not_profit_or_ambiguous_clocks(changes):
    selection, _ = period_inputs()
    values = selection.model_dump()
    values.update(changes)
    with pytest.raises(ValidationError):
        ReportedEquityPeriodSelection.model_validate(values)
