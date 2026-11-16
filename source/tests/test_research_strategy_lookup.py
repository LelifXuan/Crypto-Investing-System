"""Provenance resolution uses actual minimal SQLite/source document fixtures."""

import pytest
from sqlalchemy import func, select
from test_research_strategy_instrument import catalog
from test_research_strategy_sources import END, READ
from test_research_strategy_sources import publications as publications

from app.db.models.eventing import EventStore
from app.schemas.research_strategy_lookup import StrategyInstrumentLookup
from app.services.research_strategy_lookup import lookup_strategy_instrument


def lookup(metadata, identities=None, **changes):
    payload = dict(
        series=metadata.series,
        as_of=metadata.as_of,
        source_attempt_ids=(metadata.source_attempt_id,) if identities is None else identities,
        maximum_age_seconds=metadata.maximum_age_seconds,
        research_validity_seconds=metadata.research_validity_seconds,
    )
    return StrategyInstrumentLookup.model_validate(payload | changes)


async def test_verified_catalog_is_resolved_without_client_hash_or_writes(publications):
    metadata = await catalog(publications)
    result = await lookup_strategy_instrument(publications, lookup(metadata), now=READ)
    assert result.status == "available" and result.error_code is None
    assert result.projection.request.catalog_document_sha256 == metadata.catalog_document_sha256
    assert result.projection.request.source_attempt_id == metadata.source_attempt_id
    async with publications.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == 1


async def test_second_explicit_receipt_can_supply_catalog_without_erasing_first_error(publications):
    first = await catalog(publications, provider_code="50000")
    second = await catalog(publications)
    request = lookup(second, (first.source_attempt_id, second.source_attempt_id))
    result = await lookup_strategy_instrument(publications, request, now=READ)
    assert (
        result.status == "available"
        and result.projection.request.source_attempt_id == second.source_attempt_id
    )
    assert result.candidate_errors == ("strategy_catalog_provider_error",)


@pytest.mark.parametrize("kind", ["empty", "missing", "not_known", "wrong_market", "stale"])
async def test_no_hash_is_fabricated_for_unavailable_receipts(publications, kind):
    metadata = await catalog(publications)
    changes = {}
    identities = (metadata.source_attempt_id,)
    if kind == "empty":
        identities = ()
    elif kind == "missing":
        identities = ("research-attempt:" + "f" * 32,)
    elif kind == "not_known":
        changes["as_of"] = END
    elif kind == "wrong_market":
        changes["series"] = metadata.series.model_copy(update={"asset": "ETH"})
    else:
        changes["maximum_age_seconds"] = 1
    result = await lookup_strategy_instrument(
        publications, lookup(metadata, identities, **changes), now=READ
    )
    assert result.status == "unavailable" and result.projection is None and result.error_code


async def test_corrupt_receipt_shape_returns_unavailable_without_mutating_the_fact(publications):
    metadata = await catalog(publications)
    async with publications.database.writer_session() as session:
        row = await session.get(EventStore, metadata.source_attempt_id)
        # Deliberate corruption of an isolated fixture, never a production correction.
        row.payload = []
    result = await lookup_strategy_instrument(publications, lookup(metadata), now=READ)
    assert result.status == "unavailable"
    assert result.error_code == "strategy_catalog_archive_or_schema_invalid"
    async with publications.database.session_factory() as session:
        row = await session.get(EventStore, metadata.source_attempt_id)
        assert row.payload == []
