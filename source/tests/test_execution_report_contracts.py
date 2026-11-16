"""Public prerequisites cannot assert server knowledge or source verification."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.execution_import import canonical
from app.schemas.execution_report_inputs import ReportInputImport

NOW = datetime(2026, 10, 26, tzinfo=UTC)
EVIDENCE = dict(document_sha256="a" * 64, row_reference="synthetic-input")


def fx(**changes):
    value = dict(
        kind="FX_QUOTE",
        account_id="a",
        source="synthetic",
        input_id="fx1",
        currency="USDT",
        reporting_currency="USD",
        reporting_units_per_native="0.9999",
        price_at=NOW,
    )
    value.update(changes)
    return value


def command(fact=None, **changes):
    value = dict(request_id=str(uuid4()), fact=fx() if fact is None else fact, evidence=EVIDENCE)
    value.update(changes)
    return ReportInputImport.model_validate(value)


@pytest.mark.parametrize(
    "field", ["known_at", "recorded_by", "tenant_id", "verified", "source_validation"]
)
def test_no_public_authority_or_acceptance_fields(field):
    with pytest.raises(ValidationError):
        command(fx(**{field: "forged"}))
    with pytest.raises(ValidationError):
        command(**{field: "forged"})


@pytest.mark.parametrize("amount", [0.1, True, "NaN", "Infinity", "0", "-1"])
def test_fx_quotes_require_exact_positive_rate(amount):
    with pytest.raises(ValidationError):
        command(fx(reporting_units_per_native=amount))


def test_quotes_keep_explicit_currency_and_utc():
    value = command()
    assert canonical(value.fact)["reporting_units_per_native"] == "0.9999"
    with pytest.raises(ValidationError):
        command(fx(currency="USD"))
    with pytest.raises(ValidationError):
        command(fx(price_at=NOW.replace(tzinfo=None)))


def declaration(wallet_fact_id="wallet", **changes):
    universe = dict(
        declaration_id="declaration",
        account_id="a",
        source="assertion",
        from_exclusive=NOW,
        through_inclusive=NOW + timedelta(hours=1),
        spec_ids=[],
        currencies=["BTC", "USDT"],
        positions_complete=True,
        currencies_complete=True,
        evidence=EVIDENCE,
    )
    value = dict(
        kind="ACCOUNT_DECLARATION",
        account_id="a",
        source="assertion",
        input_id="declaration",
        declarations=dict(
            universe=universe,
            wallet_semantics=dict(
                wallet_fact_id=wallet_fact_id,
                account_id="a",
                source="assertion",
                balance_scope="TOTAL_WALLET_EXCLUDING_UNREALIZED",
                includes_reserved_collateral=True,
                liability_scope="SEPARATE",
                liabilities_complete=True,
                liabilities=[dict(currency="BTC", amount="0.000000000000000001")],
                evidence=EVIDENCE,
            ),
            valuation_policies=[],
        ),
    )
    value.update(changes)
    return value


def test_declaration_identity_must_match_its_frozen_universe():
    assert command(declaration()).fact.input_id == "declaration"
    with pytest.raises(ValidationError):
        command(declaration(account_id="b"))
    with pytest.raises(ValidationError):
        command(declaration(input_id="different"))
