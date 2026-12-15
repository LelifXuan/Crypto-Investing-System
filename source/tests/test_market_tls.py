"""First market reads share verification settings, never client state or requests."""

import asyncio
import logging
import ssl
import threading
from types import SimpleNamespace

import httpx
import pytest

from app.integrations.gateio import GateIOPublicClient
from app.services.network import http_client_factory
from app.services.network.market_tls import market_tls_lifespan, market_tls_verify
from app.services.network.okx_connections import OKXPublicConnections
from app.services.okx_market_candles import _history_reader


async def test_shared_configuration_matches_verified_httpx_defaults(monkeypatch, tmp_path):
    # The application's public market clients intentionally ignore environment
    # proxies and CA paths. Both remain explicit after moving work off-loop.
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.pem"))
    baseline = httpx.create_ssl_context(verify=True, trust_env=False)
    assert await market_tls_verify() is True
    async with market_tls_lifespan():
        ctx = await market_tls_verify()
        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
        assert ctx.verify_flags == baseline.verify_flags
        assert ctx.minimum_version == baseline.minimum_version
        assert ctx.get_ca_certs(binary_form=True) == baseline.get_ca_certs(binary_form=True)
        async with market_tls_lifespan():
            assert await market_tls_verify() is ctx
        assert await market_tls_verify() is ctx
    assert await market_tls_verify() is True
    async with market_tls_lifespan():
        assert await market_tls_verify() is not ctx


async def test_cancelling_a_reader_does_not_stop_background_preparation(monkeypatch):
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    owner_thread = threading.get_ident()
    calls = []
    value = object()

    def slow_setup(**kwargs):
        calls.append((threading.get_ident(), kwargs))
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=4)
        return value

    monkeypatch.setattr(httpx, "create_ssl_context", slow_setup)
    async with market_tls_lifespan():
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            one = asyncio.create_task(market_tls_verify())
            two = asyncio.create_task(market_tls_verify())
            await asyncio.sleep(0)
            assert not one.done() and not two.done()
            one.cancel()
            with pytest.raises(asyncio.CancelledError):
                await one
        finally:
            release.set()
        assert await two is value
    assert len(calls) == 1 and calls[0][0] != owner_thread
    assert calls[0][1] == {"verify": True, "trust_env": False}


async def test_preparation_error_keeps_verification_and_drops_lifespan(monkeypatch, caplog):
    def failed_setup(**kwargs):
        raise OSError("private file path")

    monkeypatch.setattr(httpx, "create_ssl_context", failed_setup)
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError, match="startup"):
        async with market_tls_lifespan():
            assert await market_tls_verify() is True
            raise RuntimeError("startup")
    assert await market_tls_verify() is True
    assert "market_tls_preparation_failed error=OSError" in caplog.text
    assert "private file path" not in caplog.text


async def test_gate_and_okx_share_only_the_default_context(monkeypatch):
    created = []

    class Client:
        def __init__(self, **kwargs):
            created.append(self)
            self.options = kwargs
            self.is_closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            await self.aclose()

        async def aclose(self):
            self.is_closed = True

    proxy = "http://127.0.0.1:9999"
    state = SimpleNamespace(proxy_detected=True, selected_proxy=proxy)
    monkeypatch.setattr(http_client_factory, "get_proxy_state", lambda: state)
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    async with market_tls_lifespan():
        gate = GateIOPublicClient()
        direct, other = await asyncio.gather(gate._ensure_client(), gate._ensure_client())
        assert direct is other
        fallback = await gate._ensure_proxy_client(proxy)
        pool = OKXPublicConnections()
        async with pool.reader() as pooled, _history_reader() as standalone:
            assert pooled._client is not standalone._client
            assert len(created) == 4
            context = await market_tls_verify()
            assert isinstance(context, ssl.SSLContext)
            assert all(c.options["verify"] is context for c in created)
            assert all(c.options["trust_env"] is False for c in created)
            assert "proxy" not in direct.options
            assert fallback.options["proxy"] == pooled._client.options["proxy"] == proxy
        assert not direct.is_closed and not pooled._client.is_closed
        await pool.aclose()
        await gate.aclose()
        assert all(c.is_closed for c in created)
