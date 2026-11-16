"""Raw reception clocks stay unchanged while bounded source-ahead data waits."""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_research_liquidity import book, specification
from test_research_publication import publisher as publisher

from app.integrations.okx_liquidity import OKXLiquidityClient
from app.integrations.okx_research import ResearchSourceError
from app.schemas.research_liquidity import LiquidityMarket
from app.services.research_liquidity_parser import liquidity_fact


@pytest.mark.parametrize("ahead_ms", [2700, 6000])
async def test_bounded_wait_keeps_raw_receipt_and_never_publishes_future_evidence(
    publisher, monkeypatch, ahead_ms
):
    start = datetime.now(UTC)
    clock = {"now": start}
    market = LiquidityMarket(asset="BTC")
    raw = book(start + timedelta(milliseconds=ahead_ms + 100))

    def respond(request):
        rows = [specification(market)] if "instruments" in request.url.path else raw
        return httpx.Response(200, json={"code": "0", "data": rows})

    sleeps = []

    async def advance(seconds):
        sleeps.append(seconds)
        clock["now"] += timedelta(seconds=seconds)

    class NoRateDelay:
        async def acquire(self):
            pass

    monkeypatch.setattr(asyncio, "sleep", advance)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = OKXLiquidityClient(publisher.documents, client=http, clock=lambda: clock["now"])
        client.http._rate_limit = NoRateDelay()
        spec, doc = await client.specification(market)
        if ahead_ms > 5000:
            with pytest.raises(ResearchSourceError, match="clock_ahead_excessive"):
                await client.collect(market, "book", spec, doc)
            assert sleeps == []
            return
        capture = await client.collect(market, "book", spec, doc)
    fact = liquidity_fact(capture.data, received_at=capture.available_at)
    assert capture.received_at == capture.documents[-1].received_at
    assert capture.received_at < fact.event_time <= fact.available_at
    assert fact.available_at == capture.available_at <= clock["now"]
    assert len(sleeps) == 1 and 0 < sleeps[0] < 5
    assert fact.metadata["availability_policy"] == "raw_receipt_preserved_bounded_5s_clock_wait_v1"
