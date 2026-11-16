"""Published input integration checks: exact daily data, isolation and no writes."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, Inexact, localcontext

import pytest
from sqlalchemy import func, select
from test_research_publication import Client
from test_research_publication import publisher as publisher
from test_research_workbench_api import api as api
from test_research_workbench_api import current_history

from app.db.models.eventing import EventOutbox, EventStore
from app.db.models.market import PageSnapshotCache
from app.schemas.research import ResearchSeries
from app.services.research_market_overview import read_market_overview


async def counts(publisher):
    async with publisher.database.session_factory() as session:
        return tuple(
            [
                await session.scalar(select(func.count()).select_from(model))
                for model in (EventStore, EventOutbox, PageSnapshotCache)
            ]
        )


async def seed(publisher, asset="BTC", *, product="SPOT", open_price="3", close="4"):
    series = ResearchSeries(asset=asset, timeframe="1d", product=product)
    history = current_history(series)
    last = history.candles[-1].model_copy(
        update={
            "open": Decimal(open_price),
            "close": Decimal(close),
            "high": Decimal("500"),
            "low": Decimal("1"),
        }
    )
    history = history.model_copy(update={"candles": (*history.candles[:-1], last)})
    await publisher.refresh(series, client=Client(publisher, history))
    return await publisher.read(series)


async def test_daily_exact_open_close_and_read_does_not_create_jobs_or_write(api):
    client, service, _ = api
    publisher = service.publications
    await seed(publisher)
    before = await counts(publisher)
    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        response = await client.get("/api/v1/research/market-overview")
    assert response.status_code == 200
    data = response.json()
    btc = data["observations"][0]
    assert btc["asset"] == "BTC" and btc["product"] == "SPOT"
    assert btc["open"] == "3" and btc["close"] == "4"
    assert btc["change_percent"].startswith("33.333333333333333333333333")
    assert btc["bar_close_ms"] - btc["bar_open_ms"] == 86400000
    assert btc["snapshot_id"].startswith("research-price:")
    assert [item["status"] for item in data["observations"][1:]] == ["missing"] * 3
    assert await counts(publisher) == before
    assert not service.jobs._tasks


async def test_missing_spot_never_borrows_swap_and_one_bad_archive_isolated(api):
    _, service, _ = api
    publisher = service.publications
    await seed(publisher, "BTC", product="SWAP")
    await seed(publisher, "ETH", open_price="4", close="3")
    snapshot, _ = await seed(publisher, "HYPE")
    path = publisher.documents.root / snapshot.history_document[:2]
    (path / f"{snapshot.history_document}.json.gz").write_bytes(b"damaged-owned-fixture")
    result = await read_market_overview(publisher)
    btc, eth, hype, okb = result.observations
    assert btc.status == okb.status == "missing"
    assert eth.change_percent == Decimal("-25")
    assert hype.status == "unavailable" and hype.close is None


async def test_stale_close_retained_and_future_publication_not_promoted(api):
    _, service, _ = api
    publisher = service.publications
    await seed(publisher)
    result = await read_market_overview(
        publisher, now=datetime.now(timezone.utc) + timedelta(days=3)
    )
    assert result.observations[0].status == "stale"
    assert result.observations[0].close == Decimal("4")
    result = await read_market_overview(
        publisher, now=datetime.now(timezone.utc) - timedelta(days=1)
    )
    assert result.observations[0].status == "unavailable"


async def test_compact_contract_in_openapi_and_aware_clock_required(api):
    client, service, _ = api
    publisher = service.publications
    schema = (await client.get("/openapi.json")).json()
    assert "/api/v1/research/market-overview" in schema["paths"]
    with pytest.raises(ValueError, match="requires_utc"):
        await read_market_overview(publisher, now=datetime(2026, 10, 26))
