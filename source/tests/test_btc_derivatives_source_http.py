from __future__ import annotations

import asyncio
import ssl
from decimal import Decimal

import httpx
import pytest

from app.services.btc_derivatives.sources import http as source_http
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.registry import EndpointSpec, ProviderSpec


@pytest.mark.asyncio
async def test_permanent_provider_4xx_is_not_retried(monkeypatch) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(451, json={"msg": "restricted"}, request=request)

    def fake_client_for_source(*_args, **_kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(source_http, "client_for_source", fake_client_for_source)
    provider = ProviderSpec(
        key="restricted",
        label="Restricted",
        base_url="https://example.test",
        capabilities=("perps",),
        endpoints=(),
    )
    endpoint = EndpointSpec(
        name="ticker",
        capability="perps",
        method="GET",
        path="/ticker",
        ttl_seconds=60,
    )

    with pytest.raises(RuntimeError, match="HTTP_451"):
        await SourceHttpClient().request(provider, endpoint, force=True)

    assert calls == 1


@pytest.mark.asyncio
async def test_queued_endpoints_reuse_one_tcp_session_then_release_it(monkeypatch):
    """Exercise real keep-alive across a one-slot queue without an external source."""
    connections = []
    disconnected = asyncio.Event()

    async def serve(reader, writer):
        connections.append(writer)
        try:
            while True:
                await reader.readuntil(b"\r\n\r\n")
                body = b'{"price":0.123456789123456789}'
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
                await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()
            disconnected.set()

    monkeypatch.setattr(
        source_http, "client_for_source", lambda *a, **kw: httpx.AsyncClient(trust_env=False, **kw)
    )
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        provider = ProviderSpec("local", "Local", f"http://127.0.0.1:{port}", ("perps",), ())
        source = SourceHttpClient(provider_concurrency=1)
        results = await asyncio.gather(
            *(
                source.request(
                    provider, EndpointSpec(name, "perps", "GET", "/" + name, 60), decimal_json=True
                )
                for name in ("index", "ticker", "funding")
            )
        )
        assert [r[0]["price"] for r in results] == [Decimal("0.123456789123456789")] * 3
        await asyncio.wait_for(disconnected.wait(), 2)
        assert len(connections) == 1
        assert not source._pools


@pytest.mark.asyncio
async def test_cancellation_and_provider_isolation(monkeypatch):
    clients = []
    contexts = []
    release = asyncio.Event()
    active = asyncio.Event()

    async def respond(request):
        if request.url.path == "/hold":
            active.set()
            await release.wait()
        return httpx.Response(200, json={"ok": True})

    def factory(key, **kwargs):
        contexts.append(kwargs["verify"])
        client = httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)
        clients.append((key, client))
        return client

    monkeypatch.setattr(source_http, "client_for_source", factory)
    source = SourceHttpClient(provider_concurrency=1)

    async def request(provider, name):
        return await source.request(
            ProviderSpec(provider, provider, f"https://{provider}.test", ("perps",), ()),
            EndpointSpec(name, "perps", "GET", "/" + name, 60),
        )

    first = asyncio.create_task(request("a", "hold"))
    await asyncio.wait_for(active.wait(), 2)
    queued = asyncio.create_task(request("a", "ticker"))
    await asyncio.sleep(0)
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    await request("b", "ticker")
    assert [key for key, _ in clients] == ["a", "b"]
    assert not clients[0][1].is_closed and clients[1][1].is_closed
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert clients[0][1].is_closed and not source._pools
    await request("a", "ticker")
    assert len(clients) == 3 and clients[-1][1].is_closed
    assert contexts[0] is contexts[1] is contexts[2]
    assert contexts[0].check_hostname and contexts[0].verify_mode == ssl.CERT_REQUIRED
