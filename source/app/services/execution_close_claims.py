"""Source-economic close amounts from retained facts and explicit v2 conventions.

No accounting-method fallback, cash creation, inferred history coverage, or
wallet/equity result. Theoretical realized amounts and venue quantum adjustments
remain separate so an unpayable repeating-decimal tail cannot become a claim.
"""

from dataclasses import dataclass
from datetime import datetime

from app.domain.execution.contracts import Execution, InstrumentTerms, utc
from app.domain.execution.positions import ExactAmount, replay_realizations
from app.repositories.execution_basis import economic_values
from app.schemas.execution_account_boundaries import AccountDeclarationsV2
from app.schemas.execution_basis import PositionOpeningInput
from app.schemas.execution_basis_api import PublishedBasis
from app.schemas.execution_import import StoredFill, body_hash, canonical
from app.schemas.execution_report_inputs import DeclarationFact, PublishedReportInput
from app.services.execution_source_rounding import QuantizedClose, quantize_source_close

VERSION = "source-economic-close-claims-v1"


@dataclass(frozen=True)
class EconomicCloseClaim:
    claim_id: str
    close_fact_id: str
    source: str
    executed_at: datetime
    known_at: datetime
    closed_quantity: ExactAmount
    amount: QuantizedClose


@dataclass(frozen=True)
class EconomicCloseClaims:
    formula_version: str
    account_id: str
    spec_id: str
    currency: str
    source: str
    economic_entry_method: str
    declaration_fact_id: str
    declaration_known_at: datetime
    position_fact_id: str
    position_known_at: datetime
    replay_from: datetime
    claim_opening_at: datetime
    as_of: datetime
    known_as_of: datetime
    input_hash: str
    replay_fill_fact_ids: tuple[str, ...]
    claims: tuple[EconomicCloseClaim, ...]
    source_validation: str = "importer_asserted"
    selection_only: bool = True
    required_next_checks: tuple[str, ...] = (
        "fill_prefix_coverage",
        "opening_claims",
        "source_overlap",
        "source_component_budgets",
        "cash_settlement_coverage",
        "wallet_reconciliation",
        "fx",
        "account_equity",
    )


def derive_economic_close_claims(declaration, position, fills, *, as_of, known_as_of):
    """The server selects conventions by the actual position's retained spec ID.

    A public request cannot supply an expected profit, choose the economic entry
    method, or replace the convention's position anchor during this evaluation.
    Fills before the claims opening still affect the replayed entry basis; their
    realized amount is already represented by the separately declared opening.
    """
    utc(as_of)
    utc(known_as_of)
    if as_of > known_as_of:
        raise ValueError("close_claim_cutoffs_invalid")
    if not isinstance(declaration, PublishedReportInput) or not isinstance(
        position, PublishedBasis
    ):
        raise ValueError("close_claim_retained_context_required")
    declaration = PublishedReportInput.model_validate(canonical(declaration))
    position = PublishedBasis.model_validate(canonical(position))
    if (
        not isinstance(declaration.fact, DeclarationFact)
        or not isinstance(declaration.fact.declarations, AccountDeclarationsV2)
        or body_hash(declaration.fact) != declaration.economic_hash
    ):
        raise ValueError("close_claim_v2_declaration_required_or_corrupt")
    if (
        not isinstance(position.fact, PositionOpeningInput)
        or body_hash(economic_values(position.fact)) != position.economic_hash
    ):
        raise ValueError("close_claim_position_corrupt_or_wrong_kind")
    data = declaration.fact.declarations
    scope, opening = data.universe, data.claims_opening
    spec = position.fact.specification
    account = declaration.fact.account_id
    convention = next(
        (row for row in data.economic_conventions if row.spec_id == spec.spec_id), None
    )
    if (
        position.fact.account_id != account
        or convention is None
        or convention.position_basis_fact_id != position.fact_id
    ):
        raise ValueError("close_claim_context_scope_invalid")
    mode = next(
        (row.settlement_mode for row in data.valuation_policies if row.spec_id == spec.spec_id),
        None,
    )
    if spec.payoff == "SPOT" or mode != "REALIZED_ON_CLOSE":
        raise ValueError("close_claim_realized_on_close_required")
    if convention.economic_entry_method == "UNKNOWN":
        raise ValueError("close_claim_source_entry_method_required")
    # Validate the rounding rule even when the replay contains no closes.
    quantize_source_close(ExactAmount.of(0), convention)
    if (
        not position.fact.effective_at <= opening.effective_at <= scope.from_exclusive <= as_of
        or as_of > scope.through_inclusive
        or convention.from_inclusive > position.fact.effective_at
        or convention.through_inclusive < as_of
    ):
        raise ValueError("close_claim_prefix_uncovered")
    if max(position.known_at, declaration.known_at) > known_as_of:
        raise ValueError("close_claim_context_not_yet_known")
    fills = tuple(fills)
    if len(fills) > 100000:
        raise ValueError("close_claim_input_budget_exceeded")
    facts, by_key = {}, {}
    for row in fills:
        if not isinstance(row, StoredFill):
            raise ValueError("close_claim_retained_fill_required")
        row = StoredFill.model_validate(canonical(row))
        if (
            row.fill.account_id != account
            or row.specification != spec
            or row.fill.source != convention.source
        ):
            raise ValueError("close_claim_fill_scope_invalid")
        if body_hash(dict(fill=row.fill, specification=row.specification)) != row.economic_hash:
            raise ValueError("close_claim_fill_corrupt")
        key = row.fill.source, row.fill.account_id, row.fill.fill_id
        if row.fact_id in facts or key in by_key:
            raise ValueError("close_claim_duplicate_fill_selection")
        facts[row.fact_id] = by_key[key] = row
    executions = tuple(
        Execution(**row.fill.model_dump(), known_at=row.known_at, spec_id=spec.spec_id)
        for row in facts.values()
    )
    trace = replay_realizations(
        InstrumentTerms(**spec.model_dump()),
        position.fact.domain(position.known_at),
        executions,
        as_of=as_of,
        known_as_of=known_as_of,
        method=convention.economic_entry_method,
    )
    prefix = body_hash((VERSION, declaration, position, convention))
    prefix_known = max(declaration.known_at, position.known_at)
    dependencies = {}
    for key in trace.fill_keys:
        row = by_key[key]
        prefix = body_hash((prefix, row))
        prefix_known = max(prefix_known, row.known_at)
        dependencies[key] = prefix, prefix_known
    claims = []
    for step in trace.steps:
        if step.executed_at <= opening.effective_at:
            continue
        row = by_key[step.fill_key]
        amount = quantize_source_close(step.realized_gross, convention)
        prefix, prefix_known = dependencies[step.fill_key]
        claim_id = "economic-close:" + prefix
        claims.append(
            EconomicCloseClaim(
                claim_id,
                row.fact_id,
                convention.source,
                step.executed_at,
                prefix_known,
                step.closed_quantity,
                amount,
            )
        )
    visible_ids = tuple(by_key[key].fact_id for key in trace.fill_keys)
    # Capture only visible facts: late-known/future observations cannot silently
    # change the identity of a report at the same knowledge cutoff.
    return EconomicCloseClaims(
        VERSION,
        account,
        spec.spec_id,
        spec.settlement_currency,
        convention.source,
        convention.economic_entry_method,
        declaration.fact_id,
        declaration.known_at,
        position.fact_id,
        position.known_at,
        position.fact.effective_at,
        opening.effective_at,
        as_of,
        known_as_of,
        body_hash(
            (declaration, position, tuple(facts[key] for key in visible_ids), as_of, known_as_of)
        ),
        visible_ids,
        tuple(claims),
    )
