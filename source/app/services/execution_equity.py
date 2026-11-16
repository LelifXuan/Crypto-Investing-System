"""Evaluate declared source equity independently of trade attribution.

The reader supplies all visible cash facts, not a client-picked prefix. A source
assertion is not exchange authentication. This is a read-only calculation, not
an immutable published report or asset/liability reconstruction.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from pydantic import TypeAdapter

from app.domain.execution.contracts import identity, utc
from app.domain.execution.fx import ConversionResult, NativeAmount, convert_native_amounts
from app.domain.execution.positions import ExactAmount
from app.repositories.execution_basis import economic_values
from app.schemas.execution_basis import CoverageInput, StoredBasis, WalletOpeningInput
from app.schemas.execution_basis_api import PublishedBasis
from app.schemas.execution_cash import StoredCashEvent
from app.schemas.execution_equity import ReportedEquityPeriodSelection
from app.schemas.execution_import import body_hash, canonical
from app.schemas.execution_report_inputs import DeclarationFact, PublishedReportInput
from app.services.execution_basis_coverage import CoverageAssessment, assess_selected_coverage
from app.services.execution_report_inputs import report_valuation_input

VERSION = "source-reported-equity-period-v1"


def _stored(row, model):
    if not isinstance(row, model):
        raise ValueError("equity_retained_fact_required")
    result = model.model_validate(canonical(row.model_dump(warnings=False)))
    if isinstance(result, PublishedReportInput) and body_hash(result.fact) != result.economic_hash:
        raise ValueError("equity_persisted_input_corrupt")
    if (
        isinstance(result, PublishedBasis)
        and body_hash(economic_values(result.fact)) != result.economic_hash
    ):
        raise ValueError("equity_persisted_basis_corrupt")
    if isinstance(result, StoredCashEvent) and body_hash(result.event) != result.economic_hash:
        raise ValueError("equity_persisted_cash_corrupt")
    return result


def _amount(value):
    return Fraction(value.numerator, value.denominator)


def _quotes(rows, account_id):
    checked = tuple(_stored(row, PublishedReportInput) for row in rows)
    if len({row.fact_id for row in checked}) != len(checked):
        raise ValueError("equity_duplicate_quote_selection")
    if any(row.fact.account_id != account_id or row.fact.kind != "FX_QUOTE" for row in checked):
        raise ValueError("equity_quote_scope_invalid")
    return tuple(report_valuation_input(row) for row in checked)


@dataclass(frozen=True)
class ReportedEquityPoint:
    formula_version: str
    account_id: str
    as_of: datetime
    known_as_of: datetime
    reporting_currency: str
    wallet_fact_id: str
    wallet_known_at: datetime
    declaration_fact_id: str
    declaration_known_at: datetime
    selection_hash: str
    conversion: ConversionResult | None
    equity: ExactAmount | None
    issues: tuple[str, ...]
    source_validation: str = "importer_asserted"
    method: str = "SOURCE_REPORTED_EQUITY"


def evaluate_reported_equity(
    wallet,
    declaration,
    quotes,
    *,
    account_id,
    as_of,
    known_as_of,
    reporting_currency,
    maximum_quote_age,
):
    identity(account_id)
    identity(reporting_currency)
    utc(as_of)
    utc(known_as_of)
    if as_of > known_as_of:
        raise ValueError("equity_knowledge_precedes_valuation")
    if not isinstance(maximum_quote_age, timedelta) or maximum_quote_age < timedelta(0):
        raise ValueError("equity_quote_age_invalid")
    wallet = _stored(wallet, PublishedBasis)
    declaration = _stored(declaration, PublishedReportInput)
    if not isinstance(wallet.fact, WalletOpeningInput) or not isinstance(
        declaration.fact, DeclarationFact
    ):
        raise ValueError("equity_point_fact_kind_invalid")
    inputs = declaration.fact.declarations
    scope, semantics = inputs.universe, inputs.wallet_semantics
    if wallet.fact.account_id != account_id or declaration.fact.account_id != account_id:
        raise ValueError("equity_account_mismatch")
    if semantics.wallet_fact_id != wallet.fact_id:
        raise ValueError("equity_wallet_reference_mismatch")
    quotes = tuple(quotes)
    rates = _quotes(quotes, account_id)
    issues = set()
    if wallet.fact.effective_at != as_of:
        issues.add("equity_snapshot_time_mismatch")
    if wallet.known_at > known_as_of or declaration.known_at > known_as_of:
        issues.add("equity_input_not_yet_known")
    if not scope.from_exclusive <= as_of <= scope.through_inclusive:
        issues.add("equity_snapshot_outside_declared_scope")
    if semantics.balance_scope != "REPORTED_EQUITY":
        issues.add("equity_source_scope_not_reported_equity")
    if semantics.liability_scope != "NET_INCLUDED" or not semantics.liabilities_complete:
        issues.add("equity_liabilities_not_fully_included")
    if not semantics.includes_reserved_collateral:
        issues.add("equity_reserved_collateral_not_included")
    if (
        not scope.positions_complete
        or not scope.currencies_complete
        or not wallet.fact.complete_currency_set
    ):
        issues.add("equity_account_scope_incomplete")
    if {item.currency for item in wallet.fact.balances} != set(scope.currencies):
        issues.add("equity_currency_set_mismatch")
    # A cash balance or available balance must not even get labelled as a
    # partially converted equity. Fees and floating PnL are already in this
    # explicitly declared source total, so neither is added/subtracted here.
    conversion = None
    if not issues:
        conversion = convert_native_amounts(
            (NativeAmount(item.currency, item.amount) for item in wallet.fact.balances),
            rates,
            reporting_currency=reporting_currency,
            as_of=as_of,
            known_as_of=known_as_of,
            maximum_quote_age=maximum_quote_age,
            native_balances_complete=True,
        )
        issues.update(conversion.issues)
    return ReportedEquityPoint(
        VERSION,
        account_id,
        as_of,
        known_as_of,
        reporting_currency,
        wallet.fact_id,
        wallet.known_at,
        declaration.fact_id,
        declaration.known_at,
        body_hash(
            (
                wallet,
                declaration,
                quotes,
                account_id,
                as_of,
                known_as_of,
                reporting_currency,
                maximum_quote_age.days,
                maximum_quote_age.seconds,
                maximum_quote_age.microseconds,
            )
        ),
        conversion,
        conversion.complete_total if conversion else None,
        tuple(sorted(issues)),
    )


@dataclass(frozen=True)
class ExternalFlowValue:
    cash_fact_id: str
    effective_at: datetime
    known_at: datetime
    conversion: ConversionResult


@dataclass(frozen=True)
class ReportedEquityPeriod:
    formula_version: str
    account_id: str
    period_start: datetime
    period_end: datetime
    known_as_of: datetime
    reporting_currency: str
    selection_hash: str
    start: ReportedEquityPoint
    end: ReportedEquityPoint
    coverage: tuple[CoverageAssessment, ...]
    cash_fact_ids: tuple[str, ...]
    external_flows: tuple[ExternalFlowValue, ...]
    external_known_subtotal: ExactAmount
    external_net_flow: ExactAmount | None
    equity_change: ExactAmount | None
    period_pnl: ExactAmount | None
    equity: ExactAmount | None
    issues: tuple[str, ...]
    # Independent attribution is not supplied by source-equity snapshots. Do
    # not treat missing realized/fees/benchmarks as zero, nor debit costs twice.
    realized_pnl: ExactAmount | None = None
    unrealized_pnl: ExactAmount | None = None
    unrealized_change: ExactAmount | None = None
    fees: ExactAmount | None = None
    funding: ExactAmount | None = None
    slippage_cost: ExactAmount | None = None
    source_validation: str = "importer_asserted"
    publication_status: str = "calculated_not_published"


def evaluate_reported_equity_period(
    selection,
    *,
    start_wallet,
    end_wallet,
    report_inputs,
    coverage_claims,
    cash_events,
):
    """Internal: cash_events is the reader's COMPLETE visible interval selection.

    The public selection contains identities, never a cash-event prefix or a
    boolean asserting that a caller-provided list is complete.
    """
    if not isinstance(selection, ReportedEquityPeriodSelection):
        raise ValueError("equity_period_selection_required")
    selection = ReportedEquityPeriodSelection.model_validate(canonical(selection))
    quotes = tuple(_stored(row, PublishedReportInput) for row in report_inputs)
    by_id = {row.fact_id: row for row in quotes}
    if len(by_id) != len(quotes):
        raise ValueError("equity_report_input_selection_duplicate")
    needed = {
        selection.start.declaration_fact_id,
        selection.end.declaration_fact_id,
        *selection.start.fx_fact_ids,
        *selection.end.fx_fact_ids,
        *(identity for item in selection.flow_quotes for identity in item.fx_fact_ids),
    }
    if needed != set(by_id):
        raise ValueError("equity_report_input_selection_mismatch")
    if (
        start_wallet.fact_id != selection.start.wallet_fact_id
        or end_wallet.fact_id != selection.end.wallet_fact_id
    ):
        raise ValueError("equity_wallet_selection_mismatch")
    common = dict(
        account_id=selection.account_id,
        known_as_of=selection.known_as_of,
        reporting_currency=selection.reporting_currency,
        maximum_quote_age=timedelta(seconds=selection.maximum_quote_age_seconds),
    )

    def point(wallet, chosen, as_of):
        return evaluate_reported_equity(
            wallet,
            by_id[chosen.declaration_fact_id],
            [by_id[ref] for ref in chosen.fx_fact_ids],
            as_of=as_of,
            **common,
        )

    start = point(start_wallet, selection.start, selection.period_start)
    end = point(end_wallet, selection.end, selection.period_end)
    issues = set()
    if start.equity is None:
        issues.add("equity_start_unavailable")
    if end.equity is None:
        issues.add("equity_end_unavailable")
    # The closing declaration covers ALL currencies which could have appeared
    # in the period, including currencies with zero endpoint balances.
    scope = by_id[selection.end.declaration_fact_id].fact.declarations.universe
    if (
        scope.from_exclusive > selection.period_start
        or scope.through_inclusive < selection.period_end
        or not scope.currencies_complete
        or not set(by_id[selection.start.declaration_fact_id].fact.declarations.universe.currencies)
        <= set(scope.currencies)
    ):
        issues.add("equity_period_currency_scope_incomplete")
    currencies = set(scope.currencies)
    required = {item.currency: item.sources for item in selection.cash_sources}
    if set(required) != currencies:
        issues.add("equity_period_cash_sources_incomplete")
    claims = tuple(_stored(row, PublishedBasis) for row in coverage_claims)
    if {row.fact_id for row in claims} != set(selection.coverage_fact_ids) or len(
        {row.fact_id for row in claims}
    ) != len(claims):
        raise ValueError("equity_coverage_selection_mismatch")
    if any(
        not isinstance(row.fact, CoverageInput)
        or row.fact.stream != "CASH"
        or row.fact.currency not in required
        for row in claims
    ):
        raise ValueError("equity_cash_coverage_scope_invalid")
    coverage = []
    for currency, sources in sorted(required.items()):
        if len(sources) != 1:
            issues.add("equity_cash_source_overlap_unresolved:" + currency)
        check = assess_selected_coverage(
            [
                StoredBasis.model_validate(row.model_dump(include=set(StoredBasis.model_fields)))
                for row in claims
                if row.fact.currency == currency
            ],
            account_id=selection.account_id,
            stream="CASH",
            scope_id=currency,
            required_sources=sources,
            from_exclusive=selection.period_start,
            through_inclusive=selection.period_end,
            known_as_of=selection.known_as_of,
        )
        coverage.append(check)
        if not check.declarations_cover_interval:
            issues.add("equity_cash_coverage_incomplete:" + currency)
    events = tuple(_stored(row, StoredCashEvent) for row in cash_events)
    if len({row.fact_id for row in events}) != len(events) or len(
        {(row.event.source, row.event.account_id, row.event.event_id) for row in events}
    ) != len(events):
        raise ValueError("equity_cash_selection_duplicate")
    if any(
        row.event.account_id != selection.account_id
        or row.known_at > selection.known_as_of
        or not selection.period_start < row.event.effective_at <= selection.period_end
        for row in events
    ):
        raise ValueError("equity_cash_selection_scope_invalid")
    flow_selection = {item.cash_fact_id: item.fx_fact_ids for item in selection.flow_quotes}
    externals = {
        row.fact_id
        for row in events
        if row.event.kind == "TRANSFER" and row.event.transfer_scope == "EXTERNAL"
    }
    if set(flow_selection) - externals:
        raise ValueError("equity_flow_quote_selection_inapplicable")
    flows, subtotal = [], Fraction(0)
    for row in sorted(events, key=lambda item: (item.event.effective_at, item.fact_id)):
        event = row.event
        if event.currency not in required or event.source not in required[event.currency]:
            issues.add("equity_cash_event_outside_source_scope:" + row.fact_id)
        if event.kind != "TRANSFER":
            continue
        if event.transfer_scope == "UNKNOWN":
            issues.add("equity_transfer_scope_unknown:" + row.fact_id)
        if event.transfer_scope != "EXTERNAL":
            continue
        conversion = convert_native_amounts(
            [NativeAmount(event.currency, event.wallet_delta)],
            _quotes(
                [by_id[ref] for ref in flow_selection.get(row.fact_id, ())], selection.account_id
            ),
            **{key: value for key, value in common.items() if key != "account_id"},
            as_of=event.effective_at,
            native_balances_complete=True,
        )
        flows.append(ExternalFlowValue(row.fact_id, event.effective_at, row.known_at, conversion))
        subtotal += _amount(conversion.known_converted_subtotal)
        if conversion.complete_total is None:
            issues.add("equity_external_flow_fx_unavailable:" + row.fact_id)
    flow_issues = issues - {"equity_start_unavailable", "equity_end_unavailable"}
    external = ExactAmount.of(subtotal) if not flow_issues else None
    change = (
        ExactAmount.of(_amount(end.equity) - _amount(start.equity))
        if start.equity is not None and end.equity is not None
        else None
    )
    pnl = (
        ExactAmount.of(_amount(change) - subtotal)
        if change is not None and external is not None
        else None
    )
    return ReportedEquityPeriod(
        VERSION,
        selection.account_id,
        selection.period_start,
        selection.period_end,
        selection.known_as_of,
        selection.reporting_currency,
        body_hash(
            (
                selection,
                start.selection_hash,
                end.selection_hash,
                sorted((row.fact_id, body_hash(row)) for row in quotes),
                sorted((row.fact_id, body_hash(row)) for row in claims),
                sorted((row.fact_id, body_hash(row)) for row in events),
            )
        ),
        start,
        end,
        tuple(coverage),
        tuple(sorted(row.fact_id for row in events)),
        tuple(flows),
        ExactAmount.of(subtotal),
        external,
        change,
        pnl,
        end.equity,
        tuple(sorted(issues)),
    )


def equity_result_values(result):
    """Exact rational values remain authoritative in the JSON-safe result."""
    if not isinstance(result, ReportedEquityPeriod):
        raise ValueError("equity_period_result_required")
    return TypeAdapter(ReportedEquityPeriod).dump_python(result, mode="json")
