"""Synthetic source budgets: no new cash, hidden offsets, authority or PnL."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Inexact, localcontext
from fractions import Fraction

import pytest
from pydantic import ValidationError

from app.schemas.execution_basis import BasisImport, StoredBasis
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_import import StoredFill
from app.schemas.execution_settlement import SettlementSelectionInput
from app.services.execution_settlement import reconcile_settlements

NOW = datetime(2026, 10, 26, tzinfo=UTC)
END = NOW + timedelta(hours=12)
KNOWN = NOW + timedelta(days=1)
EVIDENCE = dict(document_sha256="f" * 64, row_reference="synthetic-component")
SPEC = dict(
    spec_id="btc-linear",
    instrument_id="btc-perp",
    payoff="LINEAR",
    base_currency="BTC",
    quote_currency="USDT",
    settlement_currency="USDT",
    multiplier="1",
)
SPOT = {**SPEC, "spec_id": "btc-spot", "instrument_id": "btc-spot", "payoff": "SPOT"}


def cash(name="cash", amount="100", currency="USDT", **changes):
    event = dict(
        source="synthetic",
        account_id="a",
        event_id=name,
        kind="SETTLEMENT",
        currency=currency,
        wallet_delta=amount,
        effective_at=NOW + timedelta(hours=3),
    )
    event.update(changes)
    return StoredCashEvent(
        fact_id=name,
        sequence=1,
        event=event,
        known_at=max(NOW + timedelta(hours=4), event["effective_at"]),
        recorded_by="server-actor",
        economic_hash="c" * 64,
    )


def fill(name="fill", spec=None, **changes):
    value = dict(
        source="synthetic",
        account_id="a",
        fill_id=name,
        executed_at=NOW + timedelta(hours=1),
        signed_quantity="1",
        price="100",
    )
    value.update(changes)
    return StoredFill(
        fact_id=name,
        sequence=1,
        fill=value,
        specification=spec or SPEC,
        known_at=max(NOW + timedelta(hours=2), value["executed_at"]),
        economic_hash="e" * 64,
    )


def position(spec=None, **changes):
    value = dict(
        kind="POSITION_OPENING",
        source="synthetic",
        account_id="a",
        basis_id="b",
        effective_at=NOW,
        lots=[],
        specification=spec or SPEC,
    )
    value.update(changes)
    request = BasisImport.model_validate(
        dict(request_id="00000000-0000-4000-8000-000000000001", fact=value, evidence=EVIDENCE)
    )
    return StoredBasis(
        fact_id="basis", sequence=1, fact=request.fact, known_at=NOW, recorded_by="server-actor"
    )


def allocation(amount="100", name="alloc", purpose="DERIVATIVE_REALIZED", **changes):
    value = dict(allocation_id=name, purpose=purpose, wallet_delta=amount, evidence=EVIDENCE)
    if purpose in {
        "DERIVATIVE_REALIZED",
        "VARIATION_MARGIN",
        "SPOT_BASE_PRINCIPAL",
        "SPOT_QUOTE_PRINCIPAL",
    }:
        value.update(
            spec_id="btc-linear", fill_fact_ids=[] if purpose == "VARIATION_MARGIN" else ["fill"]
        )
    value.update(changes)
    return value


def group(allocations=None, *, name="cash", components=None, complete=True):
    return dict(
        cash_fact_id=name,
        mode="ATOMIC" if components is None else "NETTED_COMPONENTS",
        components_complete=complete,
        components=components or [],
        allocations=[allocation()] if allocations is None else allocations,
        evidence=EVIDENCE,
    )


def component(name, amount):
    return dict(component_id=name, wallet_delta=amount, evidence=EVIDENCE)


def selection(groups=None, **changes):
    value = dict(
        selection_id="selection",
        account_id="a",
        source="synthetic-classification",
        from_exclusive=NOW,
        through_inclusive=END,
        groups=[group()] if groups is None else groups,
    )
    value.update(changes)
    return SettlementSelectionInput.model_validate(value)


def reconcile(value=None, **changes):
    args = dict(
        accepted_at=KNOWN,
        recorded_by="server-actor",
        known_as_of=KNOWN,
        cash_events=(cash(),),
        fills=(fill(),),
        positions=(),
    )
    args.update(changes)
    return reconcile_settlements(value or selection(), **args)


def exact(value):
    return Fraction(value.numerator, value.denominator)


def test_source_delta_counted_once_and_classification_is_not_pnl():
    value = selection()
    before = value.model_dump_json()
    result = reconcile(value)
    assert result.selected_amounts_reconciled and result.selection_only
    assert exact(result.selected_settlement_deltas[0].value) == 100
    assert exact(result.known_allocated_by_purpose[0].value) == 100
    assert result.source_validation == "importer_asserted"
    assert not {"equity", "wallet_balance", "realized_pnl"} & asdict(result).keys()
    assert {"position_replay", "settlement_economic_match", "source_overlap", "fx"} <= set(
        result.required_next_checks
    )
    assert value.model_dump_json() == before


def test_netted_profit_and_loss_use_gross_components_without_creating_cash():
    data = selection(
        [
            group(
                [
                    allocation("200", name="p", component_id="profit", fill_fact_ids=["p"]),
                    allocation("-100", name="l", component_id="loss", fill_fact_ids=["l"]),
                ],
                components=[component("profit", "200"), component("loss", "-100")],
            )
        ]
    )
    result = reconcile(data, fills=(fill("p"), fill("l")))
    assert result.selected_amounts_reconciled
    assert exact(result.selected_settlement_deltas[0].value) == 100
    assert exact(result.events[0].allocated_net) == 100
    assert exact(result.events[0].unallocated_gross) == 0
    # Those gross offsetting allocations may not hide in one atomic net budget.
    with pytest.raises(ValueError, match="allocation_budget_exceeded"):
        reconcile(selection([group([allocation("200", name="p"), allocation("-100", name="l")])]))


@pytest.mark.parametrize(
    "allocated,gross,ready", [(None, 200, False), ("50", 100, False), ("100", 0, True)]
)
def test_zero_net_does_not_hide_unallocated_gross_components(allocated, gross, ready):
    rows = (
        []
        if allocated is None
        else [
            allocation(allocated, name="p", component_id="p"),
            allocation("-" + allocated, name="l", component_id="l"),
        ]
    )
    result = reconcile(
        selection([group(rows, components=[component("p", "100"), component("l", "-100")])]),
        cash_events=(cash(amount="0"),),
    )
    assert result.selected_amounts_reconciled is ready
    assert exact(result.events[0].unallocated_net) == 0
    assert exact(result.events[0].unallocated_gross) == gross


def test_partial_allocations_preserve_exact_unallocated_delta():
    result = reconcile(selection([group([allocation("40")])]))
    assert not result.selected_amounts_reconciled
    assert exact(result.events[0].allocated_net) == 40
    assert exact(result.events[0].unallocated_net) == 60
    assert exact(result.known_allocated_by_purpose[0].value) == 40


@pytest.mark.parametrize(
    "amount,alloc,error",
    [
        ("-10", "1", "sign_mismatch"),
        ("0", "1", "sign_mismatch"),
        ("100", "100.000000000000000001", "budget_exceeded"),
    ],
)
def test_source_signed_budget_has_no_epsilon_or_sign_flip(amount, alloc, error):
    with pytest.raises(ValueError, match=error):
        reconcile(selection([group([allocation(alloc)])]), cash_events=(cash(amount=amount),))


def test_negative_settlement_and_explicit_zero_classification_are_valid():
    assert reconcile(
        selection([group([allocation("-25")])]), cash_events=(cash(amount="-25"),)
    ).selected_amounts_reconciled
    assert not reconcile(
        selection([group([])]), cash_events=(cash(amount="0"),)
    ).selected_amounts_reconciled
    assert reconcile(
        selection([group([allocation("0")])]), cash_events=(cash(amount="0"),)
    ).selected_amounts_reconciled


def test_complete_components_must_equal_net_but_incomplete_components_are_unknown():
    rows = [allocation("200", component_id="part")]
    with pytest.raises(ValueError, match="component_net_mismatch"):
        reconcile(selection([group(rows, components=[component("part", "200")])]))
    partial = group(
        [allocation("100", component_id="part")],
        components=[component("part", "100")],
        complete=False,
    )
    result = reconcile(selection([partial]))
    assert not result.selected_amounts_reconciled
    assert result.events[0].allocated_net is None and result.events[0].unallocated_net is None
    assert result.known_allocated_by_purpose == ()
    assert exact(result.selected_settlement_deltas[0].value) == 100


@pytest.mark.parametrize(
    "key", ["known_at", "accepted_at", "recorded_by", "tenant_id", "verified", "source_validation"]
)
def test_client_cannot_mint_authority_or_server_knowledge(key):
    value = selection().model_dump(mode="json")
    value[key] = "forged"
    with pytest.raises(ValidationError):
        SettlementSelectionInput.model_validate(value)


def test_ambiguous_group_component_and_allocation_ids_are_rejected():
    with pytest.raises(ValidationError, match="selection_ambiguous"):
        selection([group(), group()])
    with pytest.raises(ValidationError, match="duplicate_component_identity"):
        selection([group([], components=[component("p", "100"), component("p", "0")])])
    with pytest.raises(ValidationError, match="duplicate_allocation_identity"):
        selection([group([allocation("50"), allocation("50")])])
    with pytest.raises(ValidationError, match="component_reference_missing"):
        selection([group([allocation(component_id="wrong")], components=[component("p", "100")])])


@pytest.mark.parametrize("kind", ["FEE", "FUNDING", "TRANSFER"])
def test_non_settlement_native_events_are_not_reinterpreted(kind):
    changes = {"kind": kind}
    if kind == "TRANSFER":
        changes["transfer_scope"] = "EXTERNAL"
    with pytest.raises(ValueError, match="cash_kind_required"):
        reconcile(cash_events=(cash(**changes),))


def test_duplicate_rows_and_duplicate_economic_event_cannot_double_cash():
    original = cash()
    with pytest.raises(ValueError, match="duplicate_fact_selection"):
        reconcile(cash_events=(original, original))
    alias = original.model_copy(update={"fact_id": "alias"})
    with pytest.raises(ValueError, match="duplicate_economic_identity"):
        reconcile(cash_events=(original, alias))
    with pytest.raises(ValueError, match="duplicate_economic_identity"):
        reconcile(fills=(fill(), fill().model_copy(update={"fact_id": "alias"})))


def test_atomic_unknown_purpose_does_not_become_trading_pnl():
    result = reconcile(selection([group([allocation(purpose="OTHER")])]))
    assert not result.selected_amounts_reconciled
    assert any("purpose_unresolved" in issue for issue in result.issues)
    adjustment = reconcile(selection([group([allocation(purpose="NON_TRADING_ADJUSTMENT")])]))
    assert adjustment.selected_amounts_reconciled
    assert adjustment.known_allocated_by_purpose[0].purpose == "NON_TRADING_ADJUSTMENT"


def test_variation_margin_uses_visible_spec_without_pretending_it_is_realized_profit():
    result = reconcile(
        selection([group([allocation(purpose="VARIATION_MARGIN")])]),
        fills=(),
        positions=(position(),),
    )
    assert result.selected_amounts_reconciled
    assert result.known_allocated_by_purpose[0].purpose == "VARIATION_MARGIN"
    assert "settlement_economic_match" in result.required_next_checks


def test_unknown_specs_or_late_fill_references_do_not_supply_attributed_amounts():
    missing = reconcile(fills=())
    assert not missing.selected_amounts_reconciled and missing.events[0].allocated_net is None
    late = fill().model_copy(update={"known_at": KNOWN + timedelta(seconds=1)})
    result = reconcile(fills=(late,))
    assert not result.selected_amounts_reconciled
    assert result.known_allocated_by_purpose == ()
    assert result.events[0].allocated_net is None


def test_cash_before_fill_and_existing_fill_link_mismatch_are_rejected():
    with pytest.raises(ValueError, match="fill_after_cash_event"):
        reconcile(
            fills=(
                fill(executed_at=NOW + timedelta(hours=5)).model_copy(update={"known_at": KNOWN}),
            )
        )
    with pytest.raises(ValueError, match="cash_fill_link_mismatch"):
        reconcile(cash_events=(cash(fill_fact_id="another"),))


@pytest.mark.parametrize("currency", ["BTC", "USD"])
def test_linear_settlement_currency_is_not_silently_converted(currency):
    with pytest.raises(ValueError, match="currency_mismatch"):
        reconcile(cash_events=(cash(currency=currency),))


def spot_case(*, base="1", quote="-100", base_alloc="1", quote_alloc="-100", fee=None):
    rows = [cash("base", base, "BTC"), cash("quote", quote)]
    base_row = allocation(
        base_alloc, name="base", purpose="SPOT_BASE_PRINCIPAL", spec_id="btc-spot"
    )
    quote_row = allocation(
        quote_alloc, name="quote", purpose="SPOT_QUOTE_PRINCIPAL", spec_id="btc-spot"
    )
    if fee is None:
        base_group = group([base_row], name="base")
    else:
        base_group = group(
            [
                {**base_row, "component_id": "principal"},
                allocation(fee, name="fee", purpose="FEE_COMPONENT", component_id="fee"),
            ],
            name="base",
            components=[component("principal", "1"), component("fee", fee)],
        )
    return selection([base_group, group([quote_row], name="quote")]), rows, (fill(spec=SPOT),)


def test_spot_principal_requires_both_legs_and_never_adds_a_second_spot_asset():
    inputs, events, fills = spot_case()
    result = reconcile(inputs, cash_events=events, fills=fills)
    assert result.selected_amounts_reconciled
    assert {row.currency: exact(row.value) for row in result.selected_settlement_deltas} == {
        "BTC": 1,
        "USDT": -100,
    }
    lone = reconcile(selection([inputs.groups[0]]), cash_events=(events[0],), fills=fills)
    assert not lone.selected_amounts_reconciled
    assert any("other_leg_missing" in issue for issue in lone.issues)


def test_spot_fill_bounds_do_not_allow_excess_or_underfilled_principal():
    inputs, events, fills = spot_case(base="2", base_alloc="2")
    with pytest.raises(ValueError, match="principal_exceeds_fill"):
        reconcile(inputs, cash_events=events, fills=fills)
    inputs, events, fills = spot_case(base="0.5", base_alloc="0.5")
    result = reconcile(inputs, cash_events=events, fills=fills)
    assert not result.selected_amounts_reconciled
    assert any("principal_incomplete" in issue for issue in result.issues)


def test_base_currency_fee_in_net_settlement_is_classification_not_a_second_debit():
    inputs, events, fills = spot_case(base="0.99", fee="-0.01")
    result = reconcile(inputs, cash_events=events, fills=fills)
    assert result.selected_amounts_reconciled
    amounts = {row.currency: exact(row.value) for row in result.selected_settlement_deltas}
    assert amounts["BTC"] == Fraction(99, 100)  # not 0.98 and not 1.98
    assert {row.purpose: exact(row.value) for row in result.known_allocated_by_purpose}[
        "FEE_COMPONENT"
    ] == Fraction(-1, 100)


def test_multiple_fragmented_spot_debits_share_one_canonical_fill_budget():
    inputs, events, fills = spot_case(quote="-40", quote_alloc="-40")
    fragment = group(
        [allocation("-60", name="q2", purpose="SPOT_QUOTE_PRINCIPAL", spec_id="btc-spot")],
        name="q2",
    )
    result = reconcile(
        selection([*inputs.groups, fragment]), cash_events=(*events, cash("q2", "-60")), fills=fills
    )
    assert result.selected_amounts_reconciled
    excessive = group(
        [allocation("-70", name="q2", purpose="SPOT_QUOTE_PRINCIPAL", spec_id="btc-spot")],
        name="q2",
    )
    with pytest.raises(ValueError, match="principal_exceeds_fill"):
        reconcile(
            selection([*inputs.groups, excessive]),
            cash_events=(*events, cash("q2", "-70")),
            fills=fills,
        )


def test_fee_and_funding_components_keep_signed_native_units():
    parts = [component("fee", "-2"), component("funding", "3")]
    rows = [
        allocation("-2", name="fee", purpose="FEE_COMPONENT", component_id="fee"),
        allocation("3", name="funding", purpose="FUNDING_COMPONENT", component_id="funding"),
    ]
    result = reconcile(
        selection([group(rows, components=parts)]), cash_events=(cash(amount="1"),), fills=()
    )
    assert result.selected_amounts_reconciled
    assert exact(result.selected_settlement_deltas[0].value) == 1
    assert {row.purpose: exact(row.value) for row in result.known_allocated_by_purpose} == {
        "FEE_COMPONENT": -2,
        "FUNDING_COMPONENT": 3,
    }


def test_server_knowledge_and_missing_cash_never_turn_into_zero():
    before = reconcile(known_as_of=END)
    assert before.events[0].allocated_net is None
    assert before.known_allocated_by_purpose == ()
    assert any("not_yet_known" in issue for issue in before.issues)
    missing = reconcile(cash_events=())
    assert missing.events[0].selected_source_delta is None
    assert missing.selected_settlement_deltas == ()
    with pytest.raises(ValueError, match="period_after_acceptance"):
        reconcile(accepted_at=NOW)


@pytest.mark.parametrize("target", ["cash", "fill", "position"])
def test_cross_account_facts_are_rejected(target):
    kwargs = (
        {"cash_events": (cash(account_id="b"),)}
        if target == "cash"
        else {"fills": (fill(account_id="b"),)}
        if target == "fill"
        else {"positions": (position(account_id="b"),)}
    )
    with pytest.raises(ValueError, match="account_mismatch"):
        reconcile(**kwargs)


def test_fractional_tails_and_low_decimal_context_preserve_exact_budgets():
    tiny = "0.000000000000000001"
    inputs = selection([group([allocation(tiny)])])
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        result = reconcile(inputs, cash_events=(cash(amount=tiny),))
    assert result.selected_amounts_reconciled
    assert exact(result.events[0].allocated_net) == Fraction(1, 10**18)
    assert exact(result.events[0].unallocated_gross) == 0


def test_order_independence_for_source_sums_does_not_guess_execution_order():
    value = selection([group(name="a"), group([allocation("-20", name="b")], name="b")])
    forward = reconcile(value, cash_events=(cash("a"), cash("b", "-20")))
    backward = reconcile(
        value.model_copy(update={"groups": tuple(reversed(value.groups))}),
        cash_events=(cash("b", "-20"), cash("a")),
    )
    assert forward == backward


def test_float_and_ambiguous_complete_flag_are_rejected():
    with pytest.raises(ValidationError):
        selection([group([allocation(0.1)])])
    with pytest.raises(ValidationError):
        selection([group(complete="true")])
    with pytest.raises(ValidationError, match="atomic_component_reference"):
        selection([group([allocation(component_id="p")])])


@pytest.mark.parametrize("clock", [NOW, END + timedelta(microseconds=1)])
def test_source_cash_outside_open_closed_period_is_not_attributed(clock):
    result = reconcile(cash_events=(cash(effective_at=clock),))
    assert not result.selected_amounts_reconciled
    assert result.selected_settlement_deltas == ()
    assert result.events[0].selected_source_delta is None
    assert result.known_allocated_by_purpose == ()
    assert any("cash_not_visible" in issue for issue in result.issues)


def test_source_cash_at_closed_endpoint_is_included():
    result = reconcile(cash_events=(cash(effective_at=END),))
    assert result.selected_amounts_reconciled
    assert exact(result.events[0].selected_source_delta) == 100


def test_late_known_cash_does_not_backfill_historical_selection():
    late = cash().model_copy(update={"known_at": KNOWN + timedelta(microseconds=1)})
    result = reconcile(cash_events=(late,))
    assert not result.selected_amounts_reconciled
    assert result.selected_settlement_deltas == ()
    assert result.events[0].selected_source_delta is None


def test_conflicting_visible_specification_terms_are_rejected():
    incompatible = {**SPEC, "multiplier": "2"}
    with pytest.raises(ValueError, match="specification_conflict"):
        reconcile(positions=(position(spec=incompatible),))
    late = position(spec=incompatible).model_copy(
        update={"known_at": KNOWN + timedelta(microseconds=1)}
    )
    assert reconcile(positions=(late,)).selected_amounts_reconciled


def test_cash_instrument_and_fill_specification_must_match_selection():
    with pytest.raises(ValueError, match="instrument_mismatch"):
        reconcile(cash_events=(cash(instrument_id="eth-perp"),))
    other = {**SPEC, "spec_id": "other-spec"}
    with pytest.raises(ValueError, match="fill_spec_mismatch"):
        reconcile(fills=(fill(spec=other),), positions=(position(),))


def test_derivative_realized_cannot_reference_a_spot_fill():
    data = selection([group([allocation(spec_id="btc-spot")])])
    with pytest.raises(ValueError, match="payoff_or_currency_mismatch"):
        reconcile(data, fills=(fill(spec=SPOT),))


def test_inverse_settlement_keeps_native_btc_without_implied_fx():
    inverse = {
        **SPEC,
        "spec_id": "btc-inverse",
        "instrument_id": "btc-usd-inverse",
        "payoff": "INVERSE",
        "quote_currency": "USD",
        "settlement_currency": "BTC",
        "multiplier": "100",
    }
    result = reconcile(
        selection([group([allocation("0.0001", spec_id="btc-inverse")])]),
        cash_events=(cash(amount="0.0001", currency="BTC"),),
        fills=(fill(spec=inverse),),
    )
    assert result.selected_amounts_reconciled
    assert result.selected_settlement_deltas[0].currency == "BTC"
    assert exact(result.selected_settlement_deltas[0].value) == Fraction(1, 10000)
    assert "fx" in result.required_next_checks


def test_multiple_cash_sources_require_overlap_resolution_before_wallet_use():
    result = reconcile(
        selection([group(name="a"), group([allocation(name="b")], name="b")]),
        cash_events=(cash("a", source="source-a"), cash("b", source="source-b")),
    )
    assert not result.selected_amounts_reconciled
    assert result.issues == ("settlement_source_overlap_unresolved:USDT",)
    # This is the sum of selected source rows, not a deduplicated wallet movement.
    assert exact(result.selected_settlement_deltas[0].value) == 200


def test_fee_rebate_preserves_positive_wallet_direction():
    result = reconcile(
        selection([group([allocation("0.5", purpose="FEE_COMPONENT")])]),
        cash_events=(cash(amount="0.5"),),
        fills=(),
    )
    assert result.selected_amounts_reconciled
    assert exact(result.known_allocated_by_purpose[0].value) == Fraction(1, 2)
    assert "inventory_fee_disposal" in result.required_next_checks


def test_forged_internal_selection_is_revalidated_without_boolean_coercion():
    original = selection()
    bad_group = original.groups[0].model_copy(update={"components_complete": "true"})
    forged = original.model_copy(update={"groups": (bad_group,)})
    with pytest.raises(ValidationError):
        reconcile(forged)


def test_unknown_reference_does_not_erase_independently_known_classification():
    first = group([allocation("10", purpose="FEE_COMPONENT")], name="known")
    second = group([allocation("20", name="unknown")], name="unknown")
    result = reconcile(
        selection([first, second]),
        cash_events=(cash("known", "10"), cash("unknown", "20")),
        fills=(),
    )
    assert not result.selected_amounts_reconciled
    assert len(result.known_allocated_by_purpose) == 1
    assert result.known_allocated_by_purpose[0].purpose == "FEE_COMPONENT"
    assert exact(result.known_allocated_by_purpose[0].value) == 10
    assert next(row for row in result.events if row.cash_fact_id == "unknown").allocated_net is None


@pytest.mark.parametrize("refs", [["fill", "fill"], ["fill", "fill-2"]])
def test_ambiguous_spot_fill_references_are_rejected(refs):
    with pytest.raises(ValidationError):
        selection([group([allocation(purpose="SPOT_BASE_PRINCIPAL", fill_fact_ids=refs)])])


def test_component_count_limit_prevents_unbounded_nested_request():
    with pytest.raises(ValidationError):
        selection([group([], components=[component(f"c{i}", "0") for i in range(1001)])])


def test_selection_rejects_naive_clock_and_reversed_period():
    with pytest.raises(ValidationError):
        selection(from_exclusive=NOW.replace(tzinfo=None))
    with pytest.raises(ValidationError, match="interval_reversed"):
        selection(from_exclusive=KNOWN)
