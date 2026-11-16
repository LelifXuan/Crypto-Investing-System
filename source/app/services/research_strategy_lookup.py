"""Read explicit known receipt IDs and resolve their matching raw catalog object."""

from app.db.models.eventing import EventStore
from app.integrations.okx_research import BASE_URL
from app.repositories.research_repository import _utc
from app.schemas.research import ResearchHistory
from app.schemas.research_price import ResearchSourceDocument
from app.schemas.research_strategy_instrument import StrategyInstrumentRequest
from app.schemas.research_strategy_lookup import StrategyInstrumentDiscovery
from app.services.research_liquidity_parser import SPEC_PATH
from app.services.research_strategy_instrument import read_strategy_instrument


async def lookup_strategy_instrument(publications, request, *, now):
    now = ResearchHistory.aware_utc(now)
    errors = []

    def unavailable(code):
        return StrategyInstrumentDiscovery(
            lookup=request, status="unavailable", error_code=code, candidate_errors=tuple(errors)
        )

    if request.as_of > now:
        return unavailable("strategy_catalog_cutoff_not_known")
    if not request.source_attempt_ids:
        return unavailable("strategy_catalog_source_attempts_missing")
    expected = {"instType": request.series.product, "instId": request.series.instrument}
    for identity in request.source_attempt_ids:
        async with publications.database.session_factory() as session:
            row = await session.get(EventStore, identity)
            if (
                row is None
                or row.event_type != "research.source_attempt.v1"
                or row.schema_version != 1
            ):
                errors.append("strategy_catalog_source_attempt_not_found")
                continue
            if _utc(row.ts_ingest) > request.as_of:
                errors.append("strategy_catalog_source_attempt_not_known")
                continue
            payload = row.payload
        if not isinstance(payload, dict):
            errors.append("strategy_catalog_archive_or_schema_invalid")
            continue
        try:
            documents = [
                ResearchSourceDocument.model_validate(value)
                for value in payload.get("documents", ())
            ]
            matches = [
                value
                for value in documents
                if value.source_url == BASE_URL + SPEC_PATH and value.parameters == expected
            ]
            if len(matches) != 1:
                errors.append("strategy_catalog_document_receipt_mismatch")
                continue
            resolved = StrategyInstrumentRequest(
                series=request.series,
                source_attempt_id=identity,
                as_of=request.as_of,
                catalog_document_sha256=matches[0].body_sha256,
                maximum_age_seconds=request.maximum_age_seconds,
                research_validity_seconds=request.research_validity_seconds,
            )
            projection = await read_strategy_instrument(publications, resolved, now=now)
            if projection.status == "available":
                return StrategyInstrumentDiscovery(
                    lookup=request,
                    status="available",
                    projection=projection,
                    candidate_errors=tuple(errors),
                )
            errors.append(projection.error_code)
        except (ValueError, OSError, TypeError, KeyError):
            errors.append("strategy_catalog_archive_or_schema_invalid")
    return unavailable(errors[-1])
