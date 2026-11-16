"""Official v2 contracts and independent frozen-v1 serialization oracles."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal, Inexact, localcontext
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.repositories.execution_report_inputs import decimal_values, scope_columns
from app.schemas.execution_account_boundaries import AccountDeclarationsV2, SettlementSelectionV2
from app.schemas.execution_import import canonical
from app.schemas.execution_report_inputs import ReportInputImport as BoundaryInputImport
from app.services.execution_settlement import reconcile_settlements
from tests.test_execution_report_contracts import EVIDENCE, NOW, declaration
from tests.test_execution_settlement import allocation, group, selection


def command(fact, *, request_id=None):
    return dict(request_id=str(request_id or uuid4()), fact=fact, evidence=EVIDENCE)


def selection_fact(value):
    return dict(
        kind="SETTLEMENT_SELECTION",
        account_id="a",
        source=value["source"],
        input_id=value["selection_id"],
        selection=value,
    )


def v2_declaration():
    value = declaration()
    d = value["declarations"]
    d["version"] = "account-declarations-v2"
    d["universe"]["spec_ids"] = ["btc"]
    d["valuation_policies"] = [
        dict(spec_id="btc", settlement_mode="REALIZED_ON_CLOSE", evidence=EVIDENCE)
    ]
    d["claims_opening"] = dict(
        effective_at=NOW,
        complete_account_claim_set=True,
        claims=[
            dict(
                claim_id="old-close",
                source="synthetic",
                source_claim_id="source-close-123",
                spec_id="btc",
                currency="USDT",
                signed_amount="100",
                evidence=EVIDENCE,
            )
        ],
        evidence=EVIDENCE,
    )
    d["economic_conventions"] = [
        dict(
            spec_id="btc",
            position_basis_fact_id="position",
            source="synthetic",
            economic_entry_method="AVG_COST",
            settlement_rounding="EXACT",
            settlement_quantum=None,
            rounding_mode=None,
            from_inclusive=NOW,
            through_inclusive=d["universe"]["through_inclusive"],
            evidence=EVIDENCE,
        )
    ]
    return value


def v2_selection():
    value = selection([group([allocation(purpose="OTHER")])]).model_dump(mode="json")
    value["version"] = "settlement-selection-v2"
    value["claim_mappings"] = [
        dict(
            allocation_id="alloc",
            opening_declaration_fact_id="opening-decl",
            opening_claim_id="old-close",
        )
    ]
    return value


def test_new_version_is_preserved_on_validation_and_every_serialization_roundtrip():
    raw = command(v2_declaration())
    row = BoundaryInputImport.model_validate(raw)
    assert isinstance(row.fact.declarations, AccountDeclarationsV2)
    restored = BoundaryInputImport.model_validate_json(row.model_dump_json())
    assert restored == row and canonical(restored) == canonical(row)
    assert restored.fact.declarations.claims_opening.claims[0].signed_amount == Decimal(100)
    values = decimal_values(restored.fact)
    assert values["/declarations/claims_opening/claims/0/signed_amount"] == Decimal(100)
    assert values["/declarations/wallet_semantics/liabilities/0/amount"] == Decimal(
        "0.000000000000000001"
    )
    assert scope_columns(restored.fact)["kind"] == "ACCOUNT_DECLARATION"


@pytest.mark.parametrize("version", ["account-declarations-v3", "account-declarations-v1", None, 2])
def test_unknown_or_forged_explicit_version_does_not_fall_back_to_v1(version):
    raw = v2_declaration()
    raw["declarations"]["version"] = version
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


def test_missing_v2_tag_cannot_silently_drop_added_input_fields():
    raw = v2_declaration()
    del raw["declarations"]["version"]
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


@pytest.mark.parametrize("field", ["claims_opening", "economic_conventions"])
def test_added_sections_are_required_not_inferred(field):
    raw = v2_declaration()
    del raw["declarations"][field]
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


@pytest.mark.parametrize(
    "amount", [0.1, True, "NaN", "Infinity", "0", "-0", "0.0000000000000000001"]
)
def test_opening_claims_require_exact_nonzero_native_amounts(amount):
    raw = v2_declaration()
    raw["declarations"]["claims_opening"]["claims"][0]["signed_amount"] = amount
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


def test_explicit_empty_complete_and_partial_sets_have_different_meanings():
    raw = v2_declaration()
    raw["declarations"]["claims_opening"]["claims"] = []
    complete = BoundaryInputImport.model_validate(command(raw)).fact.declarations.claims_opening
    raw["declarations"]["claims_opening"]["complete_account_claim_set"] = False
    partial = BoundaryInputImport.model_validate(command(raw)).fact.declarations.claims_opening
    assert complete.complete_account_claim_set and not partial.complete_account_claim_set
    assert complete.claims == partial.claims == ()
    raw["declarations"]["claims_opening"]["complete_account_claim_set"] = 1
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


@pytest.mark.parametrize("duplicate", ["same_id", "same_source_identity"])
def test_claims_cannot_duplicate_gross_balances_under_new_ids(duplicate):
    raw = v2_declaration()
    claims = raw["declarations"]["claims_opening"]["claims"]
    row = deepcopy(claims[0])
    if duplicate == "same_source_identity":
        row["claim_id"] = "new-local-id"
    claims.append(row)
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


@pytest.mark.parametrize("field,value", [("currency", "EUR"), ("spec_id", "other")])
def test_claims_cannot_escape_declared_account_scope(field, value):
    raw = v2_declaration()
    raw["declarations"]["claims_opening"]["claims"][0][field] = value
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


@pytest.mark.parametrize(
    "mode,method,allowed",
    [
        ("REALIZED_ON_CLOSE", "AVG_COST", True),
        ("REALIZED_ON_CLOSE", "FIFO", True),
        ("REALIZED_ON_CLOSE", "UNKNOWN", True),
        ("UNKNOWN", "UNKNOWN", True),
        ("VARIATION_SETTLED", "UNKNOWN", True),
        ("VARIATION_SETTLED", "AVG_COST", False),
        ("UNKNOWN", "FIFO", False),
        ("REALIZED_ON_CLOSE", "automatically", False),
    ],
)
def test_source_method_has_no_accounting_fallback_and_vm_is_not_misrepresented(
    mode, method, allowed
):
    raw = v2_declaration()
    raw["declarations"]["valuation_policies"][0]["settlement_mode"] = mode
    raw["declarations"]["economic_conventions"][0]["economic_entry_method"] = method
    if allowed:
        assert (
            BoundaryInputImport.model_validate(command(raw))
            .fact.declarations.economic_conventions[0]
            .economic_entry_method
            == method
        )
    else:
        with pytest.raises(ValidationError):
            BoundaryInputImport.model_validate(command(raw))


def test_source_entry_method_and_basis_reference_are_required():
    for field in ("economic_entry_method", "position_basis_fact_id"):
        raw = v2_declaration()
        del raw["declarations"]["economic_conventions"][0][field]
        with pytest.raises(ValidationError):
            BoundaryInputImport.model_validate(command(raw))


@pytest.mark.parametrize(
    "which", ["claim_time", "convention_start", "convention_end", "convention_duplicate"]
)
def test_boundary_times_and_one_convention_per_spec_are_explicit(which):
    raw = v2_declaration()
    conventions = raw["declarations"]["economic_conventions"]
    if which == "claim_time":
        raw["declarations"]["claims_opening"]["effective_at"] = NOW + timedelta(seconds=1)
    elif which == "convention_start":
        conventions[0]["from_inclusive"] = NOW + timedelta(seconds=1)
    elif which == "convention_end":
        conventions[0]["through_inclusive"] += timedelta(seconds=1)
    else:
        conventions.append(deepcopy(conventions[0]))
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


def test_mapping_retains_original_cash_budget_and_adds_no_new_money_field():
    original = v2_selection()
    row = BoundaryInputImport.model_validate(command(selection_fact(original)))
    selected = row.fact.selection
    assert isinstance(selected, SettlementSelectionV2)
    assert selected.groups[0].allocations[0].purpose == "OTHER"
    assert selected.groups[0].allocations[0].wallet_delta == Decimal(100)
    assert "wallet_delta" not in selected.claim_mappings[0].model_dump()
    assert BoundaryInputImport.model_validate_json(row.model_dump_json()) == row
    assert scope_columns(row.fact)["kind"] == "SETTLEMENT_SELECTION"


@pytest.mark.parametrize(
    "change", ["missing_allocation", "wrong_purpose", "duplicate", "extra_money"]
)
def test_mapping_never_relabels_known_purposes_or_creates_a_second_cash_movement(change):
    selected = v2_selection()
    if change == "missing_allocation":
        selected["claim_mappings"][0]["allocation_id"] = "missing"
    elif change == "wrong_purpose":
        selected["groups"][0]["allocations"][0] = allocation(purpose="FEE_COMPONENT")
    elif change == "duplicate":
        selected["claim_mappings"].append(deepcopy(selected["claim_mappings"][0]))
    else:
        selected["claim_mappings"][0]["wallet_delta"] = "100"
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(selection_fact(selected)))


@pytest.mark.parametrize("field", ["known_at", "recorded_by", "verified", "equity", "period_pnl"])
def test_new_version_cannot_assert_server_authority_or_profit(field):
    raw = v2_declaration()
    raw["declarations"][field] = "forged"
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


def test_legacy_budget_consumer_rejects_unrecognized_version_instead_of_claiming_success():
    selected = BoundaryInputImport.model_validate(
        command(selection_fact(v2_selection()))
    ).fact.selection
    with pytest.raises(ValidationError):
        reconcile_settlements(
            selected,
            accepted_at=NOW + timedelta(days=1),
            recorded_by="actor",
            known_as_of=NOW + timedelta(days=1),
        )


def test_new_amount_registration_is_independent_of_decimal_context():
    raw = v2_declaration()
    raw["declarations"]["claims_opening"]["claims"][0]["signed_amount"] = "0.000000000000000001"
    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        row = BoundaryInputImport.model_validate(command(raw))
        assert decimal_values(row.fact)[
            "/declarations/claims_opening/claims/0/signed_amount"
        ] == Decimal("0.000000000000000001")


@pytest.mark.parametrize("field", ["settlement_rounding", "settlement_quantum", "rounding_mode"])
def test_source_rounding_is_an_explicit_contract_not_an_infinite_precision_default(field):
    raw = v2_declaration()
    del raw["declarations"]["economic_conventions"][0][field]
    with pytest.raises(ValidationError):
        BoundaryInputImport.model_validate(command(raw))


@pytest.mark.parametrize(
    "quantum,mode,valid",
    [
        ("0.00000001", "TOWARD_ZERO", True),
        ("0.01", "HALF_EVEN", True),
        ("1", "HALF_AWAY_FROM_ZERO", True),
        ("0.01", "FLOOR", True),
        ("0.01", "CEILING", True),
        (None, "TOWARD_ZERO", False),
        ("0", "HALF_EVEN", False),
        ("-0.01", "FLOOR", False),
        ("0.01", None, False),
        (0.01, "HALF_EVEN", False),
    ],
)
def test_per_close_quantum_is_positive_exact_and_has_a_known_rounding_rule(quantum, mode, valid):
    raw = v2_declaration()
    raw["declarations"]["economic_conventions"][0].update(
        settlement_rounding="PER_CLOSE_QUANTUM",
        settlement_quantum=quantum,
        rounding_mode=mode,
    )
    if valid:
        assert BoundaryInputImport.model_validate(command(raw))
    else:
        with pytest.raises(ValidationError):
            BoundaryInputImport.model_validate(command(raw))


def test_unknown_and_event_net_rounding_stay_explicitly_unsupported():
    for policy in ("UNKNOWN", "NET_EVENT_UNSUPPORTED"):
        raw = v2_declaration()
        raw["declarations"]["economic_conventions"][0]["settlement_rounding"] = policy
        assert (
            BoundaryInputImport.model_validate(command(raw))
            .fact.declarations.economic_conventions[0]
            .settlement_rounding
            == policy
        )


def test_one_account_selection_cannot_mix_different_opening_claim_bases():
    selected = v2_selection()
    second = deepcopy(selected["groups"][0]["allocations"][0])
    second["allocation_id"] = "other"
    selected["groups"][0]["allocations"].append(second)
    selected["claim_mappings"].append(
        dict(
            allocation_id="other",
            opening_declaration_fact_id="different-basis",
            opening_claim_id="old-close",
        )
    )
    with pytest.raises(ValidationError, match="multiple_opening_claim_bases"):
        BoundaryInputImport.model_validate(command(selection_fact(selected)))
