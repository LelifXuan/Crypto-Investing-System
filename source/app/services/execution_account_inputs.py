"""Audit selected opening semantics without calling it an account PnL report.

Declarations must eventually be accepted and frozen by the server. accepted_at
and recorded_by below are INTERNAL service inputs, never public request fields.
Coverage, source overlap, settlement allocation, FX, marks and position replay
are independent mandatory next stages even when input_semantics_ready is true.
"""

from dataclasses import dataclass
from datetime import datetime

from app.domain.execution.contracts import identity, utc
from app.schemas.execution_account_report import AccountDeclarationsInput
from app.schemas.execution_basis import PositionOpeningInput, StoredBasis, WalletOpeningInput
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_import import StoredFill, canonical

VERSION = "account-input-preflight-v1-candidate"


@dataclass(frozen=True)
class InputPreflight:
    version: str
    account_id: str
    period_start: datetime
    period_end: datetime
    known_as_of: datetime
    declaration_accepted_at: datetime
    declaration_recorded_by: str
    selected_wallet_fact_id: str | None
    selected_position_fact_ids: tuple[str, ...]
    # Earlier openings remain usable, but the reader must collect/replay the
    # prefix from each basis instead of silently replacing it with a flat start.
    position_replay_from: tuple[tuple[str, datetime], ...]
    wallet_replay_from: datetime | None
    input_semantics_ready: bool
    issues: tuple[str, ...]
    source_validation: str = "importer_asserted"
    required_next_checks: tuple[str, ...] = (
        "coverage",
        "source_overlap",
        "settlement_allocation",
        "fx",
        "marks",
        "position_replay",
    )


def preflight_account_inputs(
    declarations,
    *,
    accepted_at,
    recorded_by,
    known_as_of,
    wallet=None,
    positions=(),
    fills=(),
    cash_events=(),
):
    if not isinstance(declarations, AccountDeclarationsInput):
        raise ValueError("report_declaration_dto_required")
    # Revalidate even constructed DTOs; serializer warnings are redundant here
    # because the immediately following validator rejects malformed fields.
    declarations = AccountDeclarationsInput.model_validate(
        canonical(declarations.model_dump(warnings=False))
    )
    for clock in (accepted_at, known_as_of):
        utc(clock)
    identity(recorded_by)
    scope, semantics = declarations.universe, declarations.wallet_semantics
    if scope.through_inclusive > accepted_at:
        raise ValueError("report_scope_after_server_acceptance")
    positions, fills, cash_events = tuple(positions), tuple(fills), tuple(cash_events)
    if len(positions) > 1000 or len(fills) > 100000 or len(cash_events) > 100000:
        raise ValueError("report_input_bound_exceeded")
    if any(
        not isinstance(row, StoredBasis) or not isinstance(row.fact, PositionOpeningInput)
        for row in positions
    ):
        raise ValueError("report_position_basis_contract_required")
    if wallet is not None and (
        not isinstance(wallet, StoredBasis) or not isinstance(wallet.fact, WalletOpeningInput)
    ):
        raise ValueError("report_wallet_basis_contract_required")
    if any(not isinstance(row, StoredFill) for row in fills):
        raise ValueError("report_stored_fill_required")
    if any(not isinstance(row, StoredCashEvent) for row in cash_events):
        raise ValueError("report_stored_cash_required")
    specs = [row.fact.specification.spec_id for row in positions]
    if len(specs) != len(set(specs)):
        raise ValueError("report_position_basis_selection_ambiguous")
    for rows in (positions, fills, cash_events):
        ids = [row.fact_id for row in rows]
        if len(ids) != len(set(ids)):
            raise ValueError("report_fact_selection_duplicate")
    facts = (*positions, *((wallet,) if wallet else ()))
    if len({row.fact_id for row in facts}) != len(facts):
        raise ValueError("report_fact_selection_duplicate")
    if any(row.fact.account_id != scope.account_id for row in facts):
        raise ValueError("report_basis_account_mismatch")
    if any(row.fill.account_id != scope.account_id for row in fills) or any(
        row.event.account_id != scope.account_id for row in cash_events
    ):
        raise ValueError("report_event_account_mismatch")
    issues = set()
    if accepted_at > known_as_of:
        issues.add("report_declaration_not_yet_known")
    if not scope.positions_complete:
        issues.add("report_position_universe_incomplete")
    if not scope.currencies_complete:
        issues.add("report_currency_universe_incomplete")
    allowed_specs, allowed_currencies = set(scope.spec_ids), set(scope.currencies)
    for spec in allowed_specs - set(specs):
        issues.add("report_position_basis_missing:" + spec)
    for spec in set(specs) - allowed_specs:
        issues.add("report_position_basis_outside_universe:" + spec)
    if wallet is None:
        issues.add("report_wallet_basis_missing")
    else:
        if wallet.fact_id != semantics.wallet_fact_id:
            raise ValueError("report_wallet_semantics_reference_mismatch")
        if not wallet.fact.complete_currency_set:
            issues.add("report_wallet_currencies_incomplete")
        for item in wallet.fact.balances:
            if item.currency not in allowed_currencies:
                issues.add("report_currency_outside_universe:" + item.currency)
    if semantics.balance_scope != "TOTAL_WALLET_EXCLUDING_UNREALIZED":
        issues.add("report_wallet_scope_not_total_native")
    if not semantics.includes_reserved_collateral:
        issues.add("report_reserved_collateral_unaccounted")
    if semantics.liability_scope == "UNKNOWN" or not semantics.liabilities_complete:
        issues.add("report_liabilities_incomplete")
    for liability in semantics.liabilities or ():
        if liability.currency not in allowed_currencies:
            issues.add("report_currency_outside_universe:" + liability.currency)
    policies = {policy.spec_id: policy for policy in declarations.valuation_policies}
    terms_by_spec = {row.fact.specification.spec_id: row.fact.specification for row in positions}
    for row in facts:
        if row.known_at > known_as_of:
            issues.add("report_basis_not_yet_known:" + row.fact_id)
        if row.fact.effective_at > scope.from_exclusive:
            issues.add("report_basis_after_period_start:" + row.fact_id)
    for row in positions:
        terms = row.fact.specification
        currencies = {terms.settlement_currency}
        if terms.payoff == "SPOT":
            currencies.update((terms.base_currency, terms.quote_currency))
            if terms.spec_id in policies:
                issues.add("report_spot_valuation_policy_inapplicable:" + terms.spec_id)
        for currency in currencies - allowed_currencies:
            issues.add("report_currency_outside_universe:" + currency)
        if terms.payoff != "SPOT":
            policy = policies.get(terms.spec_id)
            if policy is None or policy.settlement_mode == "UNKNOWN":
                issues.add("report_settlement_mode_unknown:" + terms.spec_id)
            elif policy.settlement_mode == "VARIATION_SETTLED":
                issues.add("report_variation_reconciliation_required:" + terms.spec_id)
    for row in fills:
        if row.known_at > known_as_of:
            issues.add("report_fill_not_yet_known:" + row.fact_id)
            continue
        if scope.from_exclusive < row.fill.executed_at <= scope.through_inclusive:
            if row.specification.spec_id not in allowed_specs:
                issues.add("report_fill_outside_universe:" + row.specification.spec_id)
            prior = terms_by_spec.get(row.specification.spec_id)
            if prior is not None and prior != row.specification:
                raise ValueError("report_specification_conflict")
    for row in cash_events:
        if row.known_at > known_as_of:
            issues.add("report_cash_not_yet_known:" + row.fact_id)
            continue
        if scope.from_exclusive < row.event.effective_at <= scope.through_inclusive:
            if row.event.currency not in allowed_currencies:
                issues.add("report_currency_outside_universe:" + row.event.currency)
    return InputPreflight(
        VERSION,
        scope.account_id,
        scope.from_exclusive,
        scope.through_inclusive,
        known_as_of,
        accepted_at,
        recorded_by,
        wallet.fact_id if wallet else None,
        tuple(row.fact_id for row in positions),
        tuple((row.fact.specification.spec_id, row.fact.effective_at) for row in positions),
        wallet.fact.effective_at if wallet else None,
        not issues,
        tuple(sorted(issues)),
    )
