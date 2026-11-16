"""Mock HTTP transport; captured public fixtures and explicitly failed responses."""

import httpx
import pytest
from test_research_macro_parser import HTML, NOW, WEEK
from test_research_macro_parser import RSS as FEED

from app.integrations.macro_public_parser import RSS, MacroSourceError
from app.integrations.macro_public_research import MacroPublicClient, RequestBudget
from app.schemas.research_macro import FORECAST_URL


@pytest.mark.asyncio
async def test_actual_public_contracts_capture_every_body_and_empty_target_week_is_valid():
    captured, requests = [], []

    def handler(request):
        requests.append(request)
        assert "authorization" not in request.headers and "api_key" not in request.url.params
        raw = (
            FEED
            if str(request.url) == RSS
            else WEEK
            if str(request.url) == FORECAST_URL
            else HTML.encode()
        )
        return httpx.Response(200, content=raw)

    async def observe(source, url, response, at):
        captured.append((source, url, response.content, at))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        api = MacroPublicClient(
            client=client, observer=observe, clock=lambda: NOW, budget=RequestBudget(0)
        )
        assert len(await api.fetch("fed_policy")) == 1
        assert await api.fetch("ff_forecasts") == []
    assert len(captured) == len(requests) == 3
    assert captured[0][2] == FEED and captured[-1][2] == WEEK


@pytest.mark.parametrize("status", [302, 401, 403, 404])
@pytest.mark.asyncio
async def test_http_failures_are_preserved_and_never_follow_redirects(status):
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(
            status,
            headers={"location": "https://example.com/redirect"},
            content=b"not a feed",
        )

    async def observe(*args):
        assert args[2].content == b"not a feed"

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        api = MacroPublicClient(
            client=client, observer=observe, clock=lambda: NOW, budget=RequestBudget(0)
        )
        with pytest.raises(MacroSourceError):
            await api.fetch("fed_policy")
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_bad_feed_never_issues_a_request_to_an_untrusted_statement_url():
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(
            200,
            content=FEED.replace(
                b"www.federalreserve.gov/newsevents/pressreleases/monetary20260916a.htm",
                b"example.com/newsevents/pressreleases/monetary20260916a.htm",
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        api = MacroPublicClient(client=client, clock=lambda: NOW, budget=RequestBudget(0))
        with pytest.raises(MacroSourceError):
            await api.fetch("fed_policy")
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_unsupported_source_makes_no_request():
    api = MacroPublicClient(clock=lambda: NOW, budget=RequestBudget(0))
    with pytest.raises(MacroSourceError):
        await api.fetch("unknown")


@pytest.mark.asyncio
async def test_direct_client_path_cannot_expand_to_another_host_or_source():
    api = MacroPublicClient(clock=lambda: NOW, budget=RequestBudget(0))
    for source, url in [
        ("fed_policy", "https://example.com"),
        ("ff_forecasts", RSS),
        ("unknown", RSS),
    ]:
        with pytest.raises(MacroSourceError):
            await api.get(source, url)


@pytest.mark.asyncio
async def test_backwards_local_clock_never_promotes_a_later_document():
    times = iter([NOW, NOW.replace(hour=2)])

    def handler(request):
        return httpx.Response(200, content=FEED if str(request.url) == RSS else HTML.encode())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        api = MacroPublicClient(client=client, clock=lambda: next(times), budget=RequestBudget(0))
        with pytest.raises(MacroSourceError, match="clock_moved_backwards"):
            await api.fetch("fed_policy")
