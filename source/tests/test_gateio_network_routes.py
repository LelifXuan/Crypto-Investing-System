"""The Gate client respects its direct-first policy and closes every route."""

import asyncio
from collections import deque
from types import SimpleNamespace

import httpx
import pytest

from app.integrations import gateio
from app.services.network.gate_history import gate_history_connections, gate_history_reader


def response(status=200):
    return httpx.Response(
        status, json={"status": "ok"}, request=httpx.Request("GET", "https://example.test")
    )


class FakeClient:
    def __init__(self, kwargs, outcomes):
        self.kwargs = kwargs
        self.outcomes = outcomes
        self.is_closed = False
        self.calls = 0

    async def get(self, url, *, params=None):
        self.calls += 1
        outcome = self.outcomes.popleft()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def aclose(self):
        self.is_closed = True


@pytest.fixture
def routes(monkeypatch):
    clients = []
    outcomes = {"direct": deque(), "proxy": deque()}

    def create(**kwargs):
        route = "proxy" if "proxy" in kwargs else "direct"
        client = FakeClient(kwargs, outcomes[route])
        clients.append(client)
        return client

    monkeypatch.setattr(gateio.httpx, "AsyncClient", create)
    monkeypatch.setattr(
        gateio,
        "get_proxy_state",
        lambda: SimpleNamespace(proxy_detected=True, selected_proxy="http://127.0.0.1:9999"),
    )
    return clients, outcomes


@pytest.mark.asyncio
async def test_direct_success_ignores_environment_proxy(routes):
    clients, outcomes = routes
    outcomes["direct"].append(response())
    client = gateio.GateIOPublicClient(base_url="https://example.test")
    assert await client.get_server_time() == {"status": "ok"}
    assert len(clients) == 1
    assert clients[0].kwargs["trust_env"] is False
    assert "proxy" not in clients[0].kwargs
    await client.aclose()
    assert clients[0].is_closed


@pytest.mark.asyncio
async def test_transport_failure_falls_back_to_explicit_proxy(routes, caplog):
    clients, outcomes = routes
    outcomes["direct"].append(httpx.ConnectError("direct secret"))
    outcomes["proxy"].append(response())
    client = gateio.GateIOPublicClient(base_url="https://example.test")
    assert await client.get_server_time() == {"status": "ok"}
    assert len(clients) == 2
    assert clients[1].kwargs["trust_env"] is False
    assert clients[1].kwargs["proxy"] == "http://127.0.0.1:9999"
    assert "gateio_direct_transport_failed: ConnectError" in caplog.text
    assert "direct secret" not in caplog.text
    await client.aclose()
    assert all(item.is_closed for item in clients)


@pytest.mark.asyncio
async def test_http_error_does_not_change_routes(routes):
    clients, outcomes = routes
    outcomes["direct"].append(response(429))
    client = gateio.GateIOPublicClient(base_url="https://example.test")
    with pytest.raises(httpx.HTTPStatusError) as error:
        await client.get_server_time()
    assert error.value.response.status_code == 429
    assert len(clients) == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_both_transport_failures_are_reported_without_secret(routes, caplog):
    clients, outcomes = routes
    outcomes["direct"].append(httpx.ConnectError("direct secret"))
    outcomes["proxy"].append(httpx.ConnectTimeout("proxy secret"))
    client = gateio.GateIOPublicClient(base_url="https://example.test")
    with pytest.raises(httpx.ConnectTimeout) as error:
        await client.get_server_time()
    assert isinstance(error.value.__cause__, httpx.ConnectError)
    assert "gateio_proxy_transport_failed: ConnectTimeout" in caplog.text
    assert "secret" not in caplog.text
    await client.aclose()
    assert all(item.is_closed for item in clients)


@pytest.mark.asyncio
async def test_no_detected_proxy_preserves_direct_failure(routes, monkeypatch):
    clients, outcomes = routes
    monkeypatch.setattr(
        gateio,
        "get_proxy_state",
        lambda: SimpleNamespace(proxy_detected=False, selected_proxy=None),
    )
    original = httpx.ConnectError("direct failed")
    outcomes["direct"].append(original)
    client = gateio.GateIOPublicClient(base_url="https://example.test")
    with pytest.raises(httpx.ConnectError) as error:
        await client.get_server_time()
    assert error.value is original
    assert len(clients) == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_cancellation_does_not_trigger_proxy_fallback(routes):
    clients, outcomes = routes
    outcomes["direct"].append(asyncio.CancelledError())
    client = gateio.GateIOPublicClient(base_url="https://example.test")
    with pytest.raises(asyncio.CancelledError):
        await client.get_server_time()
    assert len(clients) == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_rotating_proxy_does_not_close_an_inflight_route(routes, monkeypatch):
    clients, outcomes = routes
    selected = ["http://127.0.0.1:9999"]
    monkeypatch.setattr(
        gateio,
        "get_proxy_state",
        lambda: SimpleNamespace(proxy_detected=True, selected_proxy=selected[0]),
    )
    outcomes["direct"].extend([httpx.ConnectError("first"), httpx.ConnectError("second")])
    outcomes["proxy"].extend([response(), response()])
    client = gateio.GateIOPublicClient(base_url="https://example.test")
    await client.get_server_time()
    selected[0] = "http://127.0.0.1:9998"
    await client.get_server_time()
    assert len(clients) == 3
    assert not clients[1].is_closed
    await client.aclose()
    assert all(item.is_closed for item in clients)


@pytest.mark.asyncio
async def test_history_worker_reuses_transport_but_each_read_hits_gate(routes):
    clients, outcomes = routes
    outcomes["direct"].extend(response() for _ in range(4))
    async with gate_history_connections():
        for _ in range(2):
            async with gate_history_reader() as reader:
                await reader.get_server_time()
        assert len(clients) == 1 and clients[0].calls == 2
        assert not clients[0].is_closed
    assert clients[0].is_closed
    # A workspace/request outside the worker keeps single-use ownership.
    for _ in range(2):
        async with gate_history_reader() as reader:
            await reader.get_server_time()
        assert clients[-1].is_closed
    assert len(clients) == 3


@pytest.mark.asyncio
async def test_history_concurrent_reads_are_exclusive_and_park_only_one(routes):
    clients, outcomes = routes
    outcomes["direct"].extend(response() for _ in range(3))
    async with gate_history_connections():
        async with gate_history_reader() as background:
            await background.get_server_time()
            async with gate_history_reader() as foreground:
                await foreground.get_server_time()
                assert foreground is not background
            assert not any(c.is_closed for c in clients)
        assert clients[0].is_closed and not clients[1].is_closed
        async with gate_history_reader() as another:
            assert another is foreground
            await another.get_server_time()
    assert len(clients) == 2 and all(c.is_closed for c in clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["proxy", "cancel", "http"])
async def test_history_never_reuses_failed_cancelled_or_proxy_client(routes, failure):
    clients, outcomes = routes
    outcomes["direct"].append(response())
    async with gate_history_connections():
        async with gate_history_reader() as first:
            await first.get_server_time()
        if failure == "proxy":
            outcomes["direct"].append(httpx.ConnectError("direct failed"))
            outcomes["proxy"].append(response())
            async with gate_history_reader() as reader:
                await reader.get_server_time()
            assert len(clients) == 2
        else:
            cancelled = failure == "cancel"
            outcomes["direct"].append(asyncio.CancelledError() if cancelled else response(429))
            with pytest.raises(asyncio.CancelledError if cancelled else httpx.HTTPStatusError):
                async with gate_history_reader() as reader:
                    await reader.get_server_time()
            assert len(clients) == 1
        assert all(c.is_closed for c in clients)
        outcomes["direct"].append(response())
        async with gate_history_reader() as recovered:
            assert recovered is not first
            await recovered.get_server_time()
        assert "proxy" not in clients[-1].kwargs
    assert all(c.is_closed for c in clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["gateio_timeout_seconds", "gateio_base_url"])
async def test_history_replaces_client_when_source_settings_change(routes, monkeypatch, setting):
    clients, outcomes = routes
    outcomes["direct"].extend([response(), response()])
    async with gate_history_connections():
        async with gate_history_reader() as original:
            await original.get_server_time()
        new = original.timeout_seconds + 1 if "timeout" in setting else "https://changed.test"
        monkeypatch.setattr(gateio.settings, setting, new)
        async with gate_history_reader() as changed:
            assert changed is not original and clients[0].is_closed
            await changed.get_server_time()
    assert all(c.is_closed for c in clients)


@pytest.mark.asyncio
async def test_history_late_child_does_not_restore_connection_after_shutdown(routes):
    clients, outcomes = routes
    outcomes["direct"].append(response())
    acquired = asyncio.Event()
    release = asyncio.Event()

    async def child():
        async with gate_history_reader() as reader:
            await reader.get_server_time()
            acquired.set()
            await release.wait()

    async with gate_history_connections():
        task = asyncio.create_task(child())
        await asyncio.wait_for(acquired.wait(), timeout=2)
    assert not clients[0].is_closed
    release.set()
    await task
    assert clients[0].is_closed
