"""Failed publication must retain partial archive roots and complete LKG facts."""

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from test_coinglass_research import client_for, latest_closed_open
from test_research_evidence import fact
from test_research_evidence import sessions as sessions
from test_research_price import candle, history
from test_research_public_archive import public_pipeline as public_pipeline
from test_research_publication import Client
from test_research_publication import publisher as publisher

from app.db.models.eventing import EventStore
from app.integrations.okx_research import ResearchSourceError
from app.repositories.research_archive_lock import ResearchArchiveError
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import ResearchSeries
from app.services.coinglass_research import CoinGlassResearchService


async def test_price_capacity_failure_preserves_published_lkg_and_specific_availability(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    first = await publisher.refresh(
        series, client=Client(publisher, history([candle(i) for i in range(200)]))
    )
    publisher.documents.max_storage_bytes = 0
    changed = history([candle(i) for i in range(199)] + [candle(199, price="150")])
    with pytest.raises(ResearchSourceError, match="research_archive_quota_exceeded"):
        await publisher.refresh(series, client=Client(publisher, changed))
    snapshot, _ = await publisher.read(series)
    assert snapshot.snapshot_id == first["snapshot_id"]
    assert (await publisher.history(snapshot)).candles
    async with publisher.database.session_factory() as session:
        attempt = await ResearchRepository(session).source_attempt_as_of(
            series.key, as_of=datetime.now(timezone.utc)
        )
        assert attempt["error_code"] == "research_archive_quota_exceeded"


async def test_failed_second_price_page_retains_first_raw_document(publisher, monkeypatch):
    content = b'{"code":"0","data":[]}'

    class FailingClient:
        def __init__(self, *, observer, **kwargs):
            self.observer = observer

        async def history(self, series, **kwargs):
            await self.observer(
                "https://www.okx.com/api/v5/market/history-candles",
                {},
                content,
                datetime.now(timezone.utc),
            )
            raise ResearchSourceError("okx_page_two_failed")

    monkeypatch.setattr("app.services.research_publication.OKXResearchClient", FailingClient)
    series = ResearchSeries(asset="BTC", timeframe="4h")
    with pytest.raises(ResearchSourceError, match="okx_page_two_failed"):
        await publisher.refresh(series)
    async with publisher.database.session_factory() as session:
        attempt = await ResearchRepository(session).source_attempt_as_of(
            series.key, as_of=datetime.now(timezone.utc)
        )
    digest = hashlib.sha256(content).hexdigest()
    assert attempt["raw_document_hashes"] == [digest]
    assert publisher.documents.get(digest) == content


async def test_coinglass_partial_parse_failure_preserves_raw_and_already_archived_rows(tmp_path):
    stamp = latest_closed_open()
    rows = [
        {"time": stamp, "open": "100", "high": "101", "low": "99", "close": "100"},
        {"time": stamp - 14400000, "open": "100", "high": "101", "low": "99", "close": "NaN"},
    ]
    client, transport = client_for(
        tmp_path, lambda _: httpx.Response(200, json={"code": "0", "data": rows})
    )
    try:
        with pytest.raises(ResearchSourceError) as failure:
            await client.fetch("BTC", "oi")
        hashes = failure.value.archive_document_hashes
        assert len(hashes) == 2
        assert all(client.documents.get(digest) for digest in hashes)
    finally:
        await transport.aclose()


async def test_shared_client_concurrent_assets_keep_their_own_document_receipts(
    tmp_path, monkeypatch
):
    client, transport = client_for(tmp_path, lambda _: pytest.fail("unexpected network"))

    async def retrieve(path, parameters):
        row = {
            "time": latest_closed_open(),
            "open": "100",
            "high": "220",
            "low": "99",
            "close": "100" if parameters["symbol"] == "BTC" else "200",
        }
        digest = await client._archive(json.dumps({"code": "0", "data": [row]}).encode())
        await asyncio.sleep(0)
        return [row], digest, datetime.now(timezone.utc)

    monkeypatch.setattr(client, "_get", retrieve)
    try:
        results = await asyncio.gather(client.fetch("BTC", "oi"), client.fetch("ETH", "oi"))
        own = [set(metadata["archive_document_hashes"]) for _, metadata in results]
        assert len(own[0]) == len(own[1]) == 2 and own[0].isdisjoint(own[1])
        for facts, metadata in results:
            assert facts[0].metadata["parsed_row_sha256"] in metadata["archive_document_hashes"]
    finally:
        await transport.aclose()


async def test_cached_pair_catalog_requires_its_original_archive(tmp_path):
    client, transport = client_for(tmp_path, lambda _: pytest.fail("unexpected network"))
    client._pairs = [
        {
            "instrument_id": "BTC-USDT-SWAP",
            "base_asset": "BTC",
            "quote_asset": "USDT",
            "settlement_currency": "USDT",
        }
    ]
    client._pairs_at = datetime.now(timezone.utc)
    client._pair_document = client.documents.put(json.dumps(client._pairs).encode())
    try:
        assert await client._pair("BTC") == "BTC-USDT-SWAP"
        client.documents._path(client._pair_document).unlink()
        with pytest.raises(ResearchSourceError, match="coinglass_pair_archive_unavailable"):
            await client._pair("BTC")
    finally:
        await transport.aclose()


async def test_coinglass_capacity_error_is_recorded_without_discarding_prior_facts(publisher):
    async with publisher.database.writer_session() as session:
        await ResearchRepository(session).append_fact(
            fact(
                source="coinglass",
                family="leverage",
                metric="aggregate_oi_usd_4h",
                values={"close": "100"},
            ),
            recorded_at=datetime.now(timezone.utc),
        )

    class Client:
        configured = True

        async def fetch(self, asset, metric):
            error = ResearchArchiveError("research_archive_disk_reserve")
            error.archive_document_hashes = [publisher.documents.put(b"earlier accepted page")]
            raise error

    service = CoinGlassResearchService(publisher.database, Client())
    result = await service.sync("BTC")
    assert {row["error_code"] for row in result["sources"].values()} == {
        "research_archive_disk_reserve"
    }
    async with publisher.database.session_factory() as session:
        rows = (
            await session.scalars(
                select(EventStore).where(EventStore.event_type == "research.source_attempt.v1")
            )
        ).all()
        records = await ResearchRepository(session).latest_metrics(
            asset="BTC",
            source="coinglass",
            metrics=("aggregate_oi_usd_4h",),
            as_of=datetime.now(timezone.utc),
        )
    assert {row.source for row in rows} == {
        f"coinglass:BTC:{kind}" for kind in ("oi", "funding", "liquidation", "etf", "flow")
    }
    assert all(row.payload["archive_document_hashes"] for row in rows)
    assert str(records[0].fact.values["close"]) == "100"


async def test_public_capacity_failure_keeps_lkg_and_raw_captures(public_pipeline):
    service, clock, state, respond = public_pipeline
    from app.integrations.research_public import ResearchPublicClient
    from app.services.refresh_jobs import RefreshJobService

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        first = await service.sync_public(
            ResearchPublicClient(http, clock=lambda: clock[0]), asset="ETH"
        )
        assert first["validatorqueue"]["status"] == "ready"
        service.documents.max_storage_bytes = 0
        state["comment"] = "a changed page"
        clock[0] += timedelta(seconds=1)
        result = await service.sync_public(
            ResearchPublicClient(http, clock=lambda: clock[0]), asset="ETH"
        )
    assert result["validatorqueue"]["error_code"] == "research_archive_quota_exceeded"
    view = await service.view("ETH", RefreshJobService(), allow_refresh=False)
    assert view.status == "stale" and len(view.records) == 1
