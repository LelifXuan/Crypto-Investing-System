"""Synthetic report preparation; no database, source requests or equity claim."""

from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, datetime, timedelta, timezone
from decimal import Inexact, localcontext

import pytest
from pydantic import ValidationError

from app.schemas.execution_account_report import AccountDeclarationsInput, WalletSemanticsInput
from app.schemas.execution_basis import BasisImport, StoredBasis
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_import import StoredFill
from app.services.execution_account_inputs import preflight_account_inputs

NOW = datetime(2026, 10, 26, tzinfo=UTC)
ACCEPTED = NOW + timedelta(days=1)
EVIDENCE = dict(document_sha256="f" * 64, row_reference="synthetic-row")
SPEC = dict(
    spec_id="btc-linear",
    instrument_id="btc-perp",
    payoff="LINEAR",
    base_currency="BTC",
    quote_currency="USDT",
    settlement_currency="USDT",
    multiplier="0.01",
)


def declarations(*, wallet=None, universe=None, policies=None):
    terms = dict(
        wallet_fact_id="wallet",
        account_id="a",
        source="operator-assertion",
        balance_scope="TOTAL_WALLET_EXCLUDING_UNREALIZED",
        includes_reserved_collateral=True,
        liability_scope="NET_INCLUDED",
        liabilities_complete=True,
        evidence=EVIDENCE,
    )
    terms.update(wallet or {})
    scope = dict(
        declaration_id="u",
        account_id="a",
        source="operator-assertion",
        from_exclusive=NOW,
        through_inclusive=NOW + timedelta(hours=10),
        spec_ids=["btc-linear"],
        currencies=["USDT"],
        positions_complete=True,
        currencies_complete=True,
        evidence=EVIDENCE,
    )
    scope.update(universe or {})
    policies = (
        [dict(spec_id="btc-linear", settlement_mode="REALIZED_ON_CLOSE", evidence=EVIDENCE)]
        if policies is None
        else policies
    )
    return AccountDeclarationsInput.model_validate(
        dict(universe=scope, wallet_semantics=terms, valuation_policies=policies)
    )


def basis(*, position=False, fact_id=None, account="a", **changes):
    fact = dict(
        kind="POSITION_OPENING" if position else "WALLET_OPENING",
        source="synthetic",
        account_id=account,
        basis_id="start",
        effective_at=NOW,
    )
    fact.update(
        dict(specification=deepcopy(SPEC), lots=[])
        if position
        else dict(balances=[dict(currency="USDT", amount="1000")], complete_currency_set=True)
    )
    fact.update(changes)
    request = BasisImport.model_validate(
        dict(request_id="00000000-0000-4000-8000-000000000001", fact=fact, evidence=EVIDENCE)
    )
    return StoredBasis(
        fact_id=fact_id or ("position" if position else "wallet"),
        sequence=1,
        fact=request.fact,
        known_at=max(NOW, request.fact.effective_at),
        recorded_by="server-actor",
    )


def preflight(inputs=None, **changes):
    values = dict(
        accepted_at=ACCEPTED,
        recorded_by="server-actor",
        known_as_of=ACCEPTED,
        wallet=basis(),
        positions=(basis(position=True),),
    )
    values.update(changes)
    return preflight_account_inputs(inputs or declarations(), **values)


def test_semantics_ready_is_not_an_equity_or_pnl_report():
    inputs = declarations()
    before = inputs.model_dump_json()
    result = preflight(inputs)
    assert result.input_semantics_ready and result.issues == ()
    assert result.source_validation == "importer_asserted"
    assert set(result.required_next_checks) == {
        "coverage",
        "source_overlap",
        "settlement_allocation",
        "fx",
        "marks",
        "position_replay",
    }
    assert (
        not {"equity", "realized_pnl", "unrealized_pnl", "account_complete"} & asdict(result).keys()
    )
    assert inputs.model_dump_json() == before


@pytest.mark.parametrize("scope", ["AVAILABLE_ONLY", "REPORTED_EQUITY", "UNKNOWN"])
def test_available_balance_and_reported_equity_are_not_native_wallet(scope):
    result = preflight(declarations(wallet={"balance_scope": scope}))
    assert not result.input_semantics_ready
    assert "report_wallet_scope_not_total_native" in result.issues


@pytest.mark.parametrize(
    "field,issue",
    [
        ("includes_reserved_collateral", "report_reserved_collateral_unaccounted"),
        ("liabilities_complete", "report_liabilities_incomplete"),
    ],
)
def test_wallet_semantics_flags_must_not_be_inferred(field, issue):
    assert issue in preflight(declarations(wallet={field: False})).issues


@pytest.mark.parametrize(
    "field,issue",
    [
        ("positions_complete", "report_position_universe_incomplete"),
        ("currencies_complete", "report_currency_universe_incomplete"),
    ],
)
def test_universe_completeness_is_separate_from_selected_basis(field, issue):
    assert issue in preflight(declarations(universe={field: False})).issues


def test_explicit_flat_and_empty_universe_differ_from_missing_position():
    assert "report_position_basis_missing:btc-linear" in preflight(positions=()).issues
    assert preflight().input_semantics_ready  # explicit empty lot list
    empty = declarations(universe={"spec_ids": []}, policies=[])
    assert preflight(empty, positions=()).input_semantics_ready
    assert not preflight(empty, positions=(), wallet=None).input_semantics_ready
    assert (
        "report_wallet_currencies_incomplete"
        in preflight(wallet=basis(complete_currency_set=False)).issues
    )


def test_older_basis_requires_prefix_replay_without_becoming_implicitly_flat():
    earlier = NOW - timedelta(days=2)
    result = preflight(
        wallet=basis(effective_at=earlier), positions=(basis(position=True, effective_at=earlier),)
    )
    assert result.input_semantics_ready
    assert result.wallet_replay_from == earlier
    assert result.position_replay_from == (("btc-linear", earlier),)
    later = preflight(positions=(basis(position=True, effective_at=NOW + timedelta(hours=1)),))
    # The stored fact must itself have a legal server knowledge clock.
    assert "report_basis_after_period_start:position" in later.issues


def test_ambiguous_position_basis_does_not_silently_choose_newest():
    with pytest.raises(ValueError, match="selection_ambiguous"):
        preflight(positions=(basis(position=True), basis(position=True, fact_id="p2")))


@pytest.mark.parametrize("target", ["wallet", "positions"])
def test_account_binding_and_wallet_reference_are_checked(target):
    values = (
        {"wallet": basis(account="other")}
        if target == "wallet"
        else {"positions": (basis(position=True, account="other"),)}
    )
    with pytest.raises(ValueError, match="basis_account_mismatch"):
        preflight(**values)
    with pytest.raises(ValueError, match="semantics_reference_mismatch"):
        preflight(declarations(wallet={"wallet_fact_id": "another-wallet"}))


@pytest.mark.parametrize(
    "key", ["known_at", "accepted_at", "recorded_by", "tenant_id", "verified", "source_validation"]
)
def test_client_cannot_submit_authority_or_server_knowledge(key):
    raw = declarations().model_dump(mode="json")
    raw[key] = "forged"
    with pytest.raises(ValidationError):
        AccountDeclarationsInput.model_validate(raw)


@pytest.mark.parametrize("flag", ["positions_complete", "currencies_complete"])
@pytest.mark.parametrize("value", ["true", 1, None])
def test_complete_flags_are_strict_boolean(flag, value):
    with pytest.raises(ValidationError):
        declarations(universe={flag: value})


@pytest.mark.parametrize("field", ["spec_ids", "currencies"])
def test_duplicate_universe_identity_is_rejected(field):
    with pytest.raises(ValidationError, match="scope_duplicate_identity"):
        declarations(universe={field: ["duplicate", "duplicate"]})


def test_liabilities_are_not_added_twice_and_small_amounts_are_not_rounded():
    with pytest.raises(ValidationError, match="would_double_count"):
        declarations(wallet={"liabilities": [dict(currency="USDT", amount="1")]})
    with pytest.raises(ValidationError, match="separate_liabilities_required"):
        declarations(wallet={"liability_scope": "SEPARATE"})
    with pytest.raises(ValidationError):
        declarations(
            wallet={
                "liability_scope": "SEPARATE",
                "liabilities": [dict(currency="USDT", amount="-1")],
            }
        )
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        value = declarations(
            wallet={
                "liability_scope": "SEPARATE",
                "liabilities": [dict(currency="USDT", amount="0.000000000000000001")],
            }
        )
        assert str(value.wallet_semantics.liabilities[0].amount) == "1E-18"
        assert preflight(value).input_semantics_ready


def test_unknown_and_unlisted_liability_currency_remain_issues():
    assert (
        "report_liabilities_incomplete"
        in preflight(declarations(wallet={"liability_scope": "UNKNOWN"})).issues
    )
    assert (
        "report_currency_outside_universe:BTC"
        in preflight(
            declarations(
                wallet={
                    "liability_scope": "SEPARATE",
                    "liabilities": [dict(currency="BTC", amount="1")],
                }
            )
        ).issues
    )


def test_duplicates_or_float_liabilities_and_policy_ambiguity_are_rejected():
    raw = declarations().wallet_semantics.model_dump()
    raw.update(liability_scope="SEPARATE", liabilities=[dict(currency="USDT", amount="1")] * 2)
    with pytest.raises(ValidationError, match="duplicate_liability"):
        WalletSemanticsInput.model_validate(raw)
    raw["liabilities"] = [dict(currency="USDT", amount=0.1)]
    with pytest.raises(ValidationError):
        WalletSemanticsInput.model_validate(raw)
    with pytest.raises(ValidationError, match="duplicate_valuation_policy"):
        declarations(
            policies=[dict(spec_id="btc-linear", settlement_mode="UNKNOWN", evidence=EVIDENCE)] * 2
        )


@pytest.mark.parametrize(
    "mode,issue",
    [
        ("UNKNOWN", "report_settlement_mode_unknown:btc-linear"),
        ("VARIATION_SETTLED", "report_variation_reconciliation_required:btc-linear"),
    ],
)
def test_settlement_mode_cannot_be_inferred_from_linear_payoff(mode, issue):
    result = preflight(
        declarations(policies=[dict(spec_id="btc-linear", settlement_mode=mode, evidence=EVIDENCE)])
    )
    assert issue in result.issues and not result.input_semantics_ready


def test_spot_inventory_comes_from_wallet_and_is_not_a_second_derivative_value():
    spec = {**SPEC, "payoff": "SPOT", "multiplier": "1", "instrument_id": "btc-spot"}
    good = declarations(universe={"currencies": ["USDT", "BTC"]}, policies=[])
    assert preflight(
        good, positions=(basis(position=True, specification=spec),)
    ).input_semantics_ready
    assert (
        "report_currency_outside_universe:BTC"
        in preflight(
            declarations(policies=[]), positions=(basis(position=True, specification=spec),)
        ).issues
    )


def test_server_acceptance_and_knowledge_cutoffs_do_not_grant_historical_visibility():
    result = preflight(known_as_of=NOW + timedelta(hours=10))
    assert "report_declaration_not_yet_known" in result.issues
    with pytest.raises(ValueError, match="scope_after_server_acceptance"):
        preflight(accepted_at=NOW)
    for stamp in [NOW.replace(tzinfo=None), NOW.astimezone(timezone(timedelta(hours=8)))]:
        with pytest.raises(ValueError):
            preflight(known_as_of=stamp)


def test_late_cash_currency_and_unlisted_instrument_are_not_ignored():
    event = StoredCashEvent(
        fact_id="cash",
        sequence=1,
        known_at=ACCEPTED,
        recorded_by="server",
        economic_hash="a" * 64,
        event=dict(
            source="synthetic",
            account_id="a",
            event_id="one",
            kind="FUNDING",
            currency="BTC",
            wallet_delta="1",
            effective_at=NOW + timedelta(hours=1),
        ),
    )
    assert "report_currency_outside_universe:BTC" in preflight(cash_events=(event,)).issues
    late = preflight(cash_events=(event,), known_as_of=NOW + timedelta(hours=10))
    assert "report_cash_not_yet_known:cash" in late.issues
    assert "report_currency_outside_universe:BTC" not in late.issues
    fill = StoredFill(
        sequence=1,
        fact_id="fill",
        known_at=ACCEPTED,
        economic_hash="f" * 64,
        specification={**SPEC, "spec_id": "other-spec"},
        fill=dict(
            source="synthetic",
            account_id="a",
            fill_id="one",
            executed_at=NOW + timedelta(hours=1),
            signed_quantity="1",
            price="80000",
        ),
    )
    assert "report_fill_outside_universe:other-spec" in preflight(fills=(fill,)).issues


def test_pydantic_construct_cannot_bypass_input_authority_validation():
    value = declarations()
    forged = value.model_copy(
        update={"universe": value.universe.model_copy(update={"positions_complete": "yes"})}
    )
    with pytest.raises(ValidationError):
        preflight(forged)


@pytest.mark.parametrize("field,count", [("spec_ids", 1001), ("currencies", 201)])
def test_scope_lists_are_bounded_before_report_preparation(field, count):
    with pytest.raises(ValidationError):
        declarations(universe={field: [f"item-{i}" for i in range(count)]})


def test_same_basis_fact_cannot_be_both_wallet_and_position_or_rewrite_old_knowledge():
    with pytest.raises(ValueError, match="fact_selection_duplicate"):
        preflight(
            declarations(wallet={"wallet_fact_id": "position"}),
            wallet=basis(fact_id="position"),
        )
    late = basis().model_copy(update={"known_at": ACCEPTED + timedelta(hours=1)})
    result = preflight(wallet=late)
    assert "report_basis_not_yet_known:wallet" in result.issues
    assert not result.input_semantics_ready


def test_same_spec_id_with_different_terms_cannot_enter_the_report():
    fill = StoredFill(
        sequence=1,
        fact_id="fill",
        known_at=ACCEPTED,
        economic_hash="f" * 64,
        specification={**SPEC, "multiplier": "10"},
        fill=dict(
            source="synthetic",
            account_id="a",
            fill_id="one",
            executed_at=NOW + timedelta(hours=1),
            signed_quantity="1",
            price="80000",
        ),
    )
    with pytest.raises(ValueError, match="specification_conflict"):
        preflight(fills=(fill,))
