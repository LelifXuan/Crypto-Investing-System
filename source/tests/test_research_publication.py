from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_research_price import candle, history

from app.core.db import DatabaseManager
from app.db.models.eventing import EventOutbox, EventStore
from app.db.models.market import PageSnapshotCache
from app.integrations.okx_research import OKXResearchClient, ResearchSourceError
from app.repositories.research_documents import ResearchDocumentStore
from app.repositories.research_repository import ResearchRepository
from app.schemas.research import ResearchSeries
from app.services.research_price import analyze_history
from app.services.research_publication import PRICE_EVENT, ResearchPublicationService


@pytest.fixture
async def publisher(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'publication.db'}")
    async with engine.begin() as connection:
        for model in (EventStore, EventOutbox, PageSnapshotCache):
            await connection.run_sync(lambda conn, table=model.__table__: table.create(conn))
    database = DatabaseManager()
    database._session_factory = async_sessionmaker(engine, expire_on_commit=False)
    service = ResearchPublicationService(database, ResearchDocumentStore(tmp_path / "documents"))
    yield service
    await engine.dispose()


class Client:
    def __init__(self, service, payload):
        self.service = service
        self.payload = payload
        self.limits = []
        self.failure = False
        self.active = 0
        self.peak = 0

    async def history(self, series, *, max_bars):
        assert self.service.database._writer_owner is not asyncio.current_task()
        self.limits.append(max_bars)
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        if self.failure:
            raise ResearchSourceError("okx_timeout")
        return self.payload.model_copy(update={"series": series})


async def test_immutable_publication_incremental_merge_exact_readback_and_replay(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    exact = "199.12345678901234567890123456789"
    client = Client(
        publisher, history([candle(i) for i in range(199)] + [candle(199, price=exact)])
    )
    phases = []
    result = await publisher.refresh(
        series, client=client, progress=lambda *args: phases.append(args)
    )
    first, meta = await publisher.read(series)
    assert client.limits == [5000]
    assert phases[-1] == ("published", 100)
    assert first.snapshot_id == result["snapshot_id"]
    assert first.analysis.close == Decimal(exact)
    assert exact in first.model_dump_json()
    assert meta["last_full_refresh_at"]
    restored = await publisher.history(first)
    assert restored.candles[-1].close == Decimal(exact)
    replay = analyze_history(restored, now=first.analysis.calculated_at)
    assert replay["input_hash"] == first.analysis.input_hash

    # Unchanged inputs update availability checks, not immutable publication clocks.
    await publisher.refresh(series, client=client)
    unchanged, _ = await publisher.read(series)
    assert unchanged == first
    assert client.limits == [5000, 300]
    # New overlap contains only the tail; it cannot erase the calculation history.
    client.payload = history([candle(i) for i in range(190, 202)] + [candle(202, closed=False)])
    await publisher.refresh(series, client=client)
    current, _ = await publisher.read(series)
    assert current.snapshot_id != first.snapshot_id
    assert current.analysis.closed_bars == 202
    assert len((await publisher.history(current)).candles) == 202
    assert await publisher.snapshot(first.snapshot_id) == first
    async with publisher.database.session_factory() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(EventStore)
                .where(EventStore.event_type == PRICE_EVENT)
            )
            == 2
        )
        assert await session.scalar(select(func.count()).select_from(EventOutbox)) == 0


async def test_failure_keeps_full_lkg_and_writes_separate_attempt(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    client = Client(publisher, history([candle(i) for i in range(200)]))
    await publisher.refresh(series, client=client)
    before = await publisher.read(series)
    client.failure = True
    with pytest.raises(ResearchSourceError, match="okx_timeout"):
        await publisher.refresh(series, client=client)
    assert await publisher.read(series) == before
    async with publisher.database.session_factory() as session:
        attempt = await ResearchRepository(session).source_attempt_as_of(
            series.key, as_of=datetime.now(timezone.utc)
        )
        assert attempt["status"] == "source_unavailable"
        assert attempt["error_code"] == "okx_timeout"
    assert not publisher.database._write_lock.locked()


async def test_closed_correction_is_a_new_revision_and_reappearing_input_reuses_original(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    original = history([candle(i) for i in range(200)])
    client = Client(publisher, original)
    await publisher.refresh(series, client=client)
    first, _ = await publisher.read(series)
    client.payload = history([candle(199, price="299.5")])
    await publisher.refresh(series, client=client)
    corrected, _ = await publisher.read(series)
    assert corrected.analysis.close == Decimal("299.5")
    assert corrected.snapshot_id != first.snapshot_id
    assert await publisher.snapshot(first.snapshot_id) == first
    client.payload = original
    await publisher.refresh(series, client=client)
    assert (await publisher.read(series))[0] == first


async def test_network_is_bounded_to_three_and_market_identities_remain_separate(publisher):
    client = Client(publisher, history([candle(i) for i in range(130)]))
    series = [
        ResearchSeries(asset=asset, timeframe="4h", product=product)
        for asset in ("BTC", "ETH", "HYPE", "OKB")
        for product in ("SPOT", "SWAP")
    ]
    await asyncio.gather(*(publisher.refresh(item, client=client) for item in series))
    assert client.peak <= 3
    identities = [(await publisher.read(item))[0].snapshot_id for item in series]
    assert len(set(identities)) == 8
    assert not publisher.database._write_lock.locked()


def test_content_addressing_rejects_corruption_traversal_and_partial_files(tmp_path):
    archive = ResearchDocumentStore(tmp_path)
    digest = archive.put(b'{"price":"123.4567890123456789"}')
    assert archive.put(archive.get(digest)) == digest
    assert not list(tmp_path.rglob("*.pending"))
    with pytest.raises(ValueError, match="invalid_research_document_hash"):
        archive.get("../../secret")
    path = next(tmp_path.rglob("*.gz"))
    path.write_bytes(b"incomplete")
    with pytest.raises(ValueError, match="missing_or_corrupt"):
        archive.get(digest)
    with pytest.raises(ValueError, match="size_outside_limit"):
        archive.put(b"")


async def test_publication_archives_exact_source_response_bytes(publisher, monkeypatch):
    from app.services import research_publication

    raw = json.dumps(
        {
            "code": "0",
            "data": [
                [
                    str(candle(i).ts_open),
                    "100.123456789012345678901",
                    "102",
                    "99",
                    "101",
                    "2",
                    "2",
                    "200.123456789012345678901",
                    "1",
                ]
                for i in range(130)
            ],
        },
        separators=(",", ":"),
    ).encode()

    async def response(request):
        return httpx.Response(
            200, content=b'{"code":"0","data":[]}' if "after" in request.url.params else raw
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(
            research_publication, "OKXResearchClient", lambda **kw: OKXResearchClient(client, **kw)
        )
        await publisher.refresh(ResearchSeries(asset="BTC", timeframe="4h"))
    snapshot, _ = await publisher.read(ResearchSeries(asset="BTC", timeframe="4h"))
    assert len(snapshot.source_documents) == 2
    first = snapshot.source_documents[0]
    assert publisher.documents.get(first.body_sha256) == raw
    assert first.parameters == {"instId": "BTC-USDT", "bar": "4H", "limit": "300"}
    assert snapshot.input_archive_kind == "normalized_closed_ohlcv"


async def test_archive_write_failure_cannot_replace_a_published_head(publisher, monkeypatch):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    client = Client(publisher, history([candle(i) for i in range(130)]))
    await publisher.refresh(series, client=client)
    first = await publisher.read(series)
    client.payload = history([candle(i) for i in range(130, 132)])

    def fail(_):
        raise OSError("disk unavailable")

    monkeypatch.setattr(publisher.documents, "put", fail)
    with pytest.raises(ResearchSourceError):
        await publisher.refresh(series, client=client)
    assert await publisher.read(series) == first


async def test_lost_input_archive_is_restored_without_changing_publication_clocks(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    client = Client(publisher, history([candle(i) for i in range(130)]))
    await publisher.refresh(series, client=client)
    first, _ = await publisher.read(series)
    digest = first.history_document
    archive = publisher.documents.root / digest[:2] / f"{digest}.json.gz"
    archive.unlink()
    with pytest.raises(ValueError):
        await publisher.history(first)
    await publisher.refresh(series, client=client)
    restored, _ = await publisher.read(series)
    assert restored == first
    assert client.limits == [5000, 5000]
    assert (await publisher.history(restored)).candles[-1].close == first.analysis.close


async def test_corrupt_archive_is_explicit_failure_not_false_success(publisher):
    series = ResearchSeries(asset="BTC", timeframe="4h")
    client = Client(publisher, history([candle(i) for i in range(130)]))
    await publisher.refresh(series, client=client)
    first = await publisher.read(series)
    digest = first[0].history_document
    archive = publisher.documents.root / digest[:2] / f"{digest}.json.gz"
    archive.write_bytes(b"corrupt")
    with pytest.raises(ResearchSourceError):
        await publisher.refresh(series, client=client)
    assert await publisher.read(series) == first
    async with publisher.database.session_factory() as session:
        result = await ResearchRepository(session).source_attempt_as_of(
            series.key, as_of=datetime.now(timezone.utc)
        )
        assert result["status"] == "source_unavailable"
