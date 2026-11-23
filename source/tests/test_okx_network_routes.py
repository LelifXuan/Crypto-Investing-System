"""VPN/system proxy selection survives transport retries and pagination."""

import asyncio
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.integrations import okx_research as module
from app.schemas.research import ResearchSeries
from app.services.network import http_client_factory


def response(status=200, payload=None):
    return httpx.Response(
        status,
        json=payload if payload is not None else {"code": "0", "data": []},
        request=httpx.Request("GET", module.BASE_URL + module.HISTORY_PATH),
    )


@pytest.fixture
def routes(monkeypatch):
    clients, requests, outcomes = [], [], deque()

    class Client:
        def __init__(self, **kwargs):
            self.kwargs, self.closed = kwargs, False
            clients.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True

        async def get(self, url, *, params):
            requests.append((url, params.copy()))
            result = outcomes.popleft()
            if isinstance(result, BaseException):
                raise result
            return result

    monkeypatch.setattr(http_client_factory.httpx, "AsyncClient", Client)
    monkeypatch.setattr(
        http_client_factory,
        "get_proxy_state",
        lambda: SimpleNamespace(
            proxy_detected=True,
            selected_proxy="http://127.0.0.1:9999",
        ),
    )
    sleep = AsyncMock()
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    client = module.OKXResearchClient(rate_limit=SimpleNamespace(acquire=AsyncMock()))
    return client, clients, requests, outcomes, sleep


@pytest.mark.parametrize(
    "error_type",
    [
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.ProxyError,
        httpx.ReadTimeout,
        httpx.ReadError,
        httpx.RemoteProtocolError,
    ],
)
async def test_transport_retry_keeps_explicit_system_proxy(routes, error_type, caplog):
    client, clients, requests, outcomes, sleep = routes
    outcomes.extend([error_type("credentials must not be logged"), response()])
    assert await client._get(module.HISTORY_PATH, {"instId": "XAUT-USDT"}) == {
        "code": "0",
        "data": [],
    }
    assert len(requests) == len(clients) == 2
    for item in clients:
        assert item.kwargs["proxy"] == "http://127.0.0.1:9999"
        assert item.kwargs["trust_env"] is False and item.closed
    assert sleep.await_args_list[0].args == (1,)
    assert "okx_transport_failed attempt=1/3" in caplog.text
    assert "credentials must not be logged" not in caplog.text


async def test_three_failed_proxy_attempts_report_failure_without_direct_escape(routes, caplog):
    client, clients, requests, outcomes, sleep = routes
    errors = [
        httpx.ConnectError("secret"),
        httpx.ProxyError("secret"),
        httpx.ConnectTimeout("secret"),
    ]
    outcomes.extend(errors)
    with pytest.raises(
        module.ResearchSourceError, match="okx_unavailable:ConnectTimeout"
    ) as caught:
        await client._get(module.HISTORY_PATH, {})
    assert caught.value.__cause__ is errors[-1]
    assert len(clients) == len(requests) == 3
    assert all(item.closed and item.kwargs["proxy"] for item in clients)
    assert [call.args for call in sleep.await_args_list] == [(1,), (2,)]
    assert "attempt=3/3" in caplog.text and "secret" not in caplog.text


async def test_no_detected_proxy_uses_direct_with_same_bounded_retry(routes, monkeypatch):
    client, clients, _, outcomes, _ = routes
    monkeypatch.setattr(
        http_client_factory,
        "get_proxy_state",
        lambda: SimpleNamespace(
            proxy_detected=False,
            selected_proxy=None,
        ),
    )
    outcomes.extend([httpx.ConnectError("temporary"), response()])
    await client._get(module.HISTORY_PATH, {})
    assert len(clients) == 2
    assert all("proxy" not in item.kwargs and item.kwargs["trust_env"] is False for item in clients)


@pytest.mark.parametrize(
    "result,code",
    [
        (response(403), "HTTPStatusError"),
        (response(payload={"code": "51001", "data": []}), "51001"),
        (response(payload={"code": "0", "data": {}}), "okx_api_error:0"),
    ],
)
async def test_non_transient_response_never_changes_routes_or_retries(routes, result, code):
    client, clients, requests, outcomes, sleep = routes
    outcomes.append(result)
    with pytest.raises(module.ResearchSourceError, match=code):
        await client._get(module.HISTORY_PATH, {})
    assert len(clients) == len(requests) == 1 and sleep.await_count == 0


async def test_cancel_during_request_is_not_retried(routes):
    client, clients, requests, outcomes, sleep = routes
    outcomes.append(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await client._get(module.HISTORY_PATH, {})
    assert len(requests) == 1 and clients[0].closed and sleep.await_count == 0


async def test_cancel_during_backoff_stops_retry(routes):
    client, clients, requests, outcomes, sleep = routes
    outcomes.append(httpx.ConnectError("temporary"))
    sleep.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await client._get(module.HISTORY_PATH, {})
    assert len(requests) == 1 and clients[0].closed


@pytest.mark.parametrize("status", [429, 503])
async def test_transport_and_http_failures_share_one_three_attempt_budget(routes, status):
    client, clients, requests, outcomes, sleep = routes
    outcomes.extend([httpx.ProxyError("temporary"), response(status), response(status)])
    with pytest.raises(module.ResearchSourceError, match="HTTPStatusError"):
        await client._get(module.HISTORY_PATH, {})
    assert len(requests) == len(clients) == 3
    assert all(item.kwargs["proxy"] for item in clients)
    assert [call.args for call in sleep.await_args_list] == [(1,), (2,)]


async def test_pagination_retries_same_cursor_without_replacing_successful_page(routes):
    client, clients, requests, outcomes, _ = routes

    def row(stamp):
        return [str(stamp), "100", "102", "98", "101.123456789123456789", "2", "202", "202", "1"]

    outcomes.extend(
        [
            response(payload={"code": "0", "data": [row(1767312000000)]}),
            httpx.ProxyError("temporary CONNECT failure"),
            response(payload={"code": "0", "data": [row(1767225600000)]}),
        ]
    )
    result = await client.history(ResearchSeries(asset="BTC", timeframe="1d"), max_bars=2)
    assert len(result.candles) == 2
    assert str(result.candles[-1].close) == "101.123456789123456789"
    assert requests[1][1] == requests[2][1]
    assert requests[1][1]["after"] == "1767312000000"
    assert all(item.kwargs["proxy"] == "http://127.0.0.1:9999" for item in clients)
