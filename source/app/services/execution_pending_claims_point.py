"""Opening and new-close pending amounts at one historical valuation time.

Only actual cash up to the point pays an independently replayed close pool.
The original full-period selection remains immutable. This component is not
account equity: coverage, wallet, liability, mark and FX checks remain separate.
"""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from app.domain.execution.positions import ExactAmount
from app.schemas.execution_derived_values import VERSION as RATIO_WIRE_VERSION
from app.schemas.execution_derived_values import result_values
from app.schemas.execution_import import body_hash
from app.services.execution_close_claims import EconomicCloseClaims
from app.services.execution_close_settlements import (
    EconomicClosePool,
    _derive_economic_traces,
    _match_economic_pools,
)
from app.services.execution_opening_claims_point import (
    OpeningClaimsAtPoint,
    project_opening_claims_at,
)

VERSION = "captured-pending-close-claims-point-v1"


@dataclass(frozen=True)
class PendingNativePoint:
    currency: str
    pending_net: ExactAmount
    pending_gross_magnitude: ExactAmount


@dataclass(frozen=True)
class PendingClaimsAtPoint:
    formula_version: str
    account_id: str
    declaration_fact_id: str
    valuation_at: datetime
    known_as_of: datetime
    input_hash: str
    opening: OpeningClaimsAtPoint
    derived_closes: tuple[EconomicCloseClaims, ...]
    close_pools: tuple[EconomicClosePool, ...]
    native_totals: tuple[PendingNativePoint, ...] | None
    selected_payments_valid: bool
    all_new_close_pools_settled: bool
    issues: tuple[str, ...]
    ratio_wire_version: str = RATIO_WIRE_VERSION
    source_validation: str = "importer_asserted"
    required_next_checks: tuple[str, ...] = (
        "account_universe",
        "fill_prefix_coverage",
        "cash_coverage",
        "wallet_reconciliation",
        "shared_spot_inventory",
        "liabilities",
        "marks",
        "fx",
        "account_equity",
        "period_pnl",
    )


def project_pending_claims_at(capture, *, valuation_at):
    # This verifies the entire sealed capture before financial consumption.
    opening = project_opening_claims_at(capture, valuation_at=valuation_at)
    header = capture.header
    fills = tuple(row for row in capture.fills if row.fill.executed_at <= valuation_at)
    derived, issues = _derive_economic_traces(
        header.declaration,
        header.specifications,
        fills,
        header.positions,
        as_of=valuation_at,
        known_as_of=header.plan.known_as_of,
    )
    issues.update(item.code for item in opening.issues)
    scoped_cash = {view.original_fact_id: set(view.cash_fact_ids) for view in opening.views}
    entries = tuple(
        (original.fact_id, group.cash_fact_id, allocation)
        for original in header.selections
        for group in original.fact.selection.groups
        if group.cash_fact_id in scoped_cash.get(original.fact_id, ())
        for allocation in group.allocations
    )
    event_status = {
        (row.selection_fact_id, row.cash_fact_id): row.remaining_issues
        for row in opening.source_events
    }
    pools, pool_issues = _match_economic_pools(
        derived,
        {row.spec_id: row for row in header.specifications},
        {row.fact_id: row for row in capture.cash_events if row.event.effective_at <= valuation_at},
        entries,
        event_status,
    )
    issues.update(pool_issues)
    totals = None
    if not issues:
        native = {
            row.currency: [
                Fraction(row.residual_net.numerator, row.residual_net.denominator),
                Fraction(
                    row.residual_gross_magnitude.numerator, row.residual_gross_magnitude.denominator
                ),
            ]
            for row in opening.native_totals
        }
        for pool in pools:
            pending = pool.remaining_selected_close_amount
            value = Fraction(pending.numerator, pending.denominator)
            net = native.setdefault(pool.currency, [Fraction(), Fraction()])
            net[0] += value
            net[1] += abs(value)
        totals = tuple(
            PendingNativePoint(currency, ExactAmount.of(net), ExactAmount.of(gross))
            for currency, (net, gross) in sorted(native.items())
        )
    result = PendingClaimsAtPoint(
        VERSION,
        header.account_id,
        header.declaration.fact_id,
        valuation_at,
        header.plan.known_as_of,
        body_hash(
            (
                VERSION,
                RATIO_WIRE_VERSION,
                opening.input_hash,
                tuple(result_values(row) for _, row in sorted(derived.items())),
                tuple(result_values(row) for row in pools),
            )
        ),
        opening,
        tuple(row for _, row in sorted(derived.items())),
        pools,
        totals,
        not issues,
        not issues and all(row.remaining_selected_close_amount.numerator == 0 for row in pools),
        tuple(sorted(issues)),
    )
    result_values(result)
    return result
