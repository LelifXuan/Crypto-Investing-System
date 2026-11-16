"""Catalog receipt provenance, native units and known change deadlines."""

import json
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_research_strategy_sources import END, READ
from test_research_strategy_sources import publications as publications

from app.db.models.eventing import EventOutbox, EventStore
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import ResearchSeries
from app.schemas.research_momentum import _epoch_ms
from app.schemas.research_strategy_instrument import StrategyInstrumentRequest
from app.services.research_strategy_instrument import read_strategy_instrument


async def catalog(
    service,
    *,
    product="SPOT",
    changes=None,
    receipt_at=END,
    recorded_at=None,
    provider_code="0",
    raw_body=None,
):
    swap = product == "SWAP"
    series = ResearchSeries(asset="BTC", product=product, timeframe="4h")
    actual = dict(
        instId=series.instrument,
        instType=product,
        state="live",
        baseCcy="" if swap else "BTC",
        quoteCcy="" if swap else "USDT",
        tickSz="0.1",
        lotSz="1" if swap else "0.000001",
        minSz="1" if swap else "0.001",
        maxMktSz="10000",
        maxMktAmt="",
        ctType="linear" if swap else "",
        settleCcy="USDT" if swap else "",
        ctValCcy="BTC" if swap else "",
        ctVal="0.01" if swap else "",
        ctMult="2" if swap else "",
        lever="100" if swap else "",
        listTime="",
        expTime="",
        upcChg=[],
    )
    actual.update(changes or {})
    body = raw_body or json.dumps(dict(code=provider_code, data=[actual])).encode()
    digest = service.documents.put(body)
    at = recorded_at or receipt_at + timedelta(seconds=2)
    document = dict(
        source_url="https://www.okx.com/api/v5/public/instruments",
        parameters=dict(instType=product, instId=series.instrument),
        received_at=receipt_at.isoformat(),
        body_sha256=digest,
    )
    payload = dict(
        status="ready",
        market=dict(asset="BTC", product=product),
        kind="book",
        checked_at=at.isoformat(),
        documents=[document],
        fact_count=0,
    )
    async with service.database.writer_session() as session:
        identity = await ResearchRepository(session).append_source_attempt(
            f"okx-liquidity:{series.instrument}:book",
            payload,
            at=at,
        )
    return StrategyInstrumentRequest(
        series=series,
        source_attempt_id=identity,
        catalog_document_sha256=digest,
        as_of=READ,
        maximum_age_seconds=3600,
        research_validity_seconds=2592000,
    )


@pytest.mark.parametrize("product", ["SPOT", "SWAP"])
async def test_actual_archived_catalog_units_limits_and_read_only(publications, product):
    request = await catalog(publications, product=product)
    async with publications.database.session_factory() as session:
        before = await session.scalar(select(func.count()).select_from(EventStore))
    result = await read_strategy_instrument(publications, request, now=READ)
    assert result.status == "available" and result.error_code is None
    spec = result.instrument
    assert spec.instrument_id == request.series.instrument
    assert spec.tick_size.as_tuple().exponent == -1
    assert spec.maximum_market_quantity == 10000
    assert spec.base_units_per_quantity == (1 if product == "SPOT" else Decimal("0.02"))
    assert str(spec.base_units_per_quantity) in {"1", "0.02"}
    assert spec.source_document == request.catalog_document_sha256
    assert spec.specification_basis == "verified_okx_public_catalog"
    assert spec.validity_basis == "explicit_research_window_not_live_approval"
    assert result.known_at == END + timedelta(seconds=2)
    assert result.execution_authority == "none"
    async with publications.database.session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(EventStore)) == before
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_known_upcoming_change_caps_research_window(publications):
    deadline = END + timedelta(days=1)
    request = await catalog(
        publications,
        changes=dict(
            upcChg=[dict(param="tickSz", newValue="1", effTime=str(_epoch_ms(deadline)))],
        ),
    )
    result = await read_strategy_instrument(publications, request, now=READ)
    assert result.status == "available" and result.instrument.valid_until == deadline
    request = request.model_copy(
        update={"as_of": deadline + timedelta(minutes=1), "maximum_age_seconds": 86400}
    )
    result = await read_strategy_instrument(
        publications, request, now=deadline + timedelta(minutes=1)
    )
    assert result.status == "unavailable"  # old receipt cannot survive its known change


async def test_late_database_write_cannot_refresh_old_catalog_receipt(publications):
    request = await catalog(publications, receipt_at=END - timedelta(days=1), recorded_at=END)
    result = await read_strategy_instrument(publications, request, now=READ)
    assert result.status == "unavailable" and result.error_code == "strategy_catalog_stale"


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"state": "post_only"}, "okx_liquidity_instrument_not_live"),
        ({"state": "suspend"}, "okx_liquidity_instrument_not_live"),
        ({"instId": "ETH-USDT"}, "okx_liquidity_market_mismatch"),
        ({"quoteCcy": "USD"}, "okx_liquidity_currency_mismatch"),
        ({"maxMktSz": ""}, "strategy_catalog_archive_or_schema_invalid"),
        ({"maxMktSz": 1.2}, "strategy_catalog_archive_or_schema_invalid"),
        (
            {"listTime": str(_epoch_ms(END + timedelta(days=1)))},
            "strategy_catalog_instrument_not_yet_listed",
        ),
    ],
)
async def test_invalid_catalog_cannot_supply_tradable_spec(publications, changes, code):
    request = await catalog(publications, changes=changes)
    result = await read_strategy_instrument(publications, request, now=READ)
    assert result.status == "unavailable" and result.instrument is None
    assert result.error_code == code


async def test_inverse_contract_and_duplicate_keys_are_rejected(publications):
    request = await catalog(publications, product="SWAP", changes=dict(ctType="inverse"))
    result = await read_strategy_instrument(publications, request, now=READ)
    assert (
        result.status == "unavailable"
        and result.error_code == "okx_liquidity_contract_units_unsupported"
    )
    request = await catalog(publications, raw_body=b'{"code":"0","code":"1","data":[]}')
    result = await read_strategy_instrument(publications, request, now=READ)
    assert (
        result.status == "unavailable"
        and result.error_code == "strategy_catalog_archive_or_schema_invalid"
    )


async def test_source_provenance_cutoff_and_provider_failure_are_explicit(publications):
    request = await catalog(publications, provider_code="50000")
    result = await read_strategy_instrument(publications, request, now=READ)
    assert result.error_code == "strategy_catalog_provider_error"
    missing = request.model_copy(update={"catalog_document_sha256": "e" * 64})
    result = await read_strategy_instrument(publications, missing, now=READ)
    assert result.error_code == "strategy_catalog_document_receipt_mismatch"
    early = request.model_copy(update={"as_of": END})
    result = await read_strategy_instrument(publications, early, now=READ)
    assert result.error_code == "strategy_catalog_source_attempt_not_known"
