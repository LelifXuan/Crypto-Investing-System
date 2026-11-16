"""Union explicitly selected coverage claims, independently for each source.

Declaration coverage is not exchange verification, account equity or permission.
No last-event inference, latest-claim selection, statement-row or FX conversion.
"""

from dataclasses import dataclass
from datetime import datetime

from app.domain.execution.contracts import identity, utc
from app.schemas.execution_basis import CoverageInput, StoredBasis


@dataclass(frozen=True)
class UncoveredInterval:
    from_exclusive: datetime
    through_inclusive: datetime


@dataclass(frozen=True)
class SourceCoverage:
    source: str
    selected_visible_fact_ids: tuple[str, ...]
    gaps: tuple[UncoveredInterval, ...]


@dataclass(frozen=True)
class CoverageAssessment:
    formula_version: str
    account_id: str
    stream: str
    scope_id: str
    from_exclusive: datetime
    through_inclusive: datetime
    known_as_of: datetime
    sources: tuple[SourceCoverage, ...]
    declarations_cover_interval: bool
    source_validation: str = "importer_asserted"


def assess_selected_coverage(
    claims,
    *,
    account_id,
    stream,
    scope_id,
    required_sources,
    from_exclusive,
    through_inclusive,
    known_as_of,
):
    for value in (account_id, scope_id):
        identity(value)
    for stamp in (from_exclusive, through_inclusive, known_as_of):
        utc(stamp)
    if not from_exclusive <= through_inclusive <= known_as_of:
        raise ValueError("coverage_assessment_clocks_invalid")
    if stream not in {"FILLS", "CASH"}:
        raise ValueError("coverage_assessment_stream_invalid")
    if not isinstance(required_sources, (tuple, list)):
        raise ValueError("coverage_required_sources_list_required")
    required_sources = tuple(required_sources)
    for source in required_sources:
        identity(source)
    if not required_sources or len(set(required_sources)) != len(required_sources):
        raise ValueError("coverage_required_sources_explicit_unique")
    by_id, by_claim_key = {}, {}
    for row in claims:
        if not isinstance(row, StoredBasis) or not isinstance(row.fact, CoverageInput):
            raise ValueError("coverage_stored_claim_required")
        row = StoredBasis.model_validate(row.model_dump(include=set(StoredBasis.model_fields)))
        claim = row.fact
        actual_scope = claim.spec_id if stream == "FILLS" else claim.currency
        if (
            claim.account_id != account_id
            or claim.stream != stream
            or actual_scope != scope_id
            or claim.source not in required_sources
        ):
            raise ValueError("coverage_assessment_scope_mismatch")
        previous = by_id.get(row.fact_id)
        if previous is not None and previous != row:
            raise ValueError("coverage_fact_identity_conflict")
        key = claim.source, claim.account_id, claim.coverage_id
        previous_claim = by_claim_key.get(key)
        if previous_claim is not None and previous_claim != row:
            raise ValueError("coverage_declaration_identity_conflict")
        by_id[row.fact_id] = row
        by_claim_key[key] = row
    results = []
    for source in sorted(required_sources):
        visible = sorted(
            (
                row
                for row in by_id.values()
                if row.fact.source == source and row.known_at <= known_as_of
            ),
            key=lambda row: (row.fact.from_exclusive, row.fact.through_inclusive, row.fact_id),
        )
        cursor, gaps, used = from_exclusive, [], []
        for row in visible:
            start = max(row.fact.from_exclusive, from_exclusive)
            finish = min(row.fact.through_inclusive, through_inclusive)
            if start >= finish:
                continue
            used.append(row.fact_id)
            if start > cursor:
                gaps.append(UncoveredInterval(cursor, start))
            cursor = max(cursor, finish)
        if cursor < through_inclusive:
            gaps.append(UncoveredInterval(cursor, through_inclusive))
        results.append(SourceCoverage(source, tuple(used), tuple(gaps)))
    return CoverageAssessment(
        formula_version="selected-coverage-intervals-v1-candidate",
        account_id=account_id,
        stream=stream,
        scope_id=scope_id,
        from_exclusive=from_exclusive,
        through_inclusive=through_inclusive,
        known_as_of=known_as_of,
        sources=tuple(results),
        declarations_cover_interval=all(not item.gaps for item in results),
    )
