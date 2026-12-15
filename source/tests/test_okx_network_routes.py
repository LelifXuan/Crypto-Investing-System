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
            await self.aclose()

        async def aclose(self):
            assert not self.closed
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


@pytest.mark.parametrize("finish", ["limit", "empty", "cancel", "invalid"])
async def test_spot_candle_window_reuses_then_closes_one_client(routes, finish):
    from app.services.okx_market_candles import fetch_okx_spot_candles

    _, clients, requests, outcomes, _ = routes
    instrument = SimpleNamespace(
        venue="OKX",
        instrument_id="xqqq-usdt",
        symbol="XQQQ-USDT",
        base_ccy="XQQQ",
        quote_ccy="USDT",
        settle_ccy="USDT",
        metadata_json={"okx": {"instId": "XQQQ-USDT", "product_type": "spot"}},
    )

    def page(stamp):
        row = [str(stamp), "100", "102", "98", "101.123456789123456789", "2", "202", "202", "1"]
        return response(payload={"code": "0", "data": [row]})

    outcomes.extend(
        [
            page(1767312000000),
            httpx.ReadError("disconnect"),
            {
                "limit": page(1767225600000),
                "empty": response(),
                "cancel": asyncio.CancelledError(),
                "invalid": response(payload={"code": "0", "data": [["invalid"]]}),
            }[finish],
        ]
    )
    fetch = fetch_okx_spot_candles(instrument, "1d", 2, utc_daily=True)
    if finish == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await fetch
    elif finish == "invalid":
        with pytest.raises(module.ResearchSourceError, match="okx_invalid_candle_shape"):
            await fetch
    else:
        bars = await fetch
        assert len(bars) == (2 if finish == "limit" else 1)
        assert str(bars[-1].close) == "101.123456789123456789"
    assert len(clients) == 1 and clients[0].closed
    assert clients[0].kwargs["proxy"] == "http://127.0.0.1:9999"
    assert clients[0].kwargs["trust_env"] is False
    assert len(requests) == 3 and requests[1] == requests[2]
    assert requests[1][1]["after"] == "1767312000000"
    assert all(params["bar"] == "1Dutc" for _, params in requests)


@pytest.fixture
def chart_routes(routes, monkeypatch):
    from app.services import okx_market_candles as candles

    state = http_client_factory.get_proxy_state()
    monkeypatch.setattr(http_client_factory, "get_proxy_state", lambda: state)
    return candles, routes[1]


async def test_chart_worker_returns_one_idle_connection_and_closes_on_stop(
    chart_routes, monkeypatch
):
    from app.workers.precompute_worker import PrecomputeWorker

    candles, clients = chart_routes
    worker = PrecomputeWorker()
    ready = asyncio.Event()

    async def run():
        async with candles._history_reader() as daily:
            assert daily._client is clients[0]
        async with candles._history_reader() as weekly:
            assert daily._client is weekly._client
            assert daily._rate_limit is weekly._rate_limit
        ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "_run_queue", run)
    monkeypatch.setattr(worker, "_serve_visible_charts", asyncio.Event().wait)
    worker._task = asyncio.create_task(worker._run_loop())
    try:
        await asyncio.wait_for(ready.wait(), 2)
        assert len(clients) == 1 and not clients[0].closed
        # A request task outside this worker cannot borrow the idle connection.
        async with candles._history_reader() as independent:
            assert independent._client is clients[1]
        assert clients[1].closed and not clients[0].closed
    finally:
        await worker.stop()
    assert all(c.closed for c in clients)


async def test_worker_history_proxy_change_retires_connection(chart_routes, monkeypatch):
    candles, clients = chart_routes
    async with candles.chart_history_connections():
        async with candles._history_reader():
            assert "proxy" in clients[0].kwargs
        direct = SimpleNamespace(proxy_detected=False, selected_proxy=None)
        monkeypatch.setattr(http_client_factory, "get_proxy_state", lambda: direct)
        async with candles._history_reader():
            assert clients[0].closed
            assert "proxy" not in clients[1].kwargs
            assert clients[1].kwargs["trust_env"] is False
    assert all(c.closed for c in clients)


async def test_worker_history_overlap_does_not_block_foreground_or_leak(chart_routes):
    candles, clients = chart_routes
    async with candles.chart_history_connections():
        async with candles._history_reader() as idle:
            async with candles._history_reader() as visible:
                assert idle._client is not visible._client
                assert idle._rate_limit is visible._rate_limit
        assert clients[0].closed and not clients[1].closed
        async with candles._history_reader() as reader:
            assert reader._client is clients[1]
    assert all(c.closed for c in clients)


@pytest.mark.parametrize("error", [asyncio.CancelledError, module.ResearchSourceError])
async def test_failed_history_read_discards_client(chart_routes, error):
    candles, clients = chart_routes
    async with candles.chart_history_connections():
        with pytest.raises(error):
            async with candles._history_reader():
                raise error
        assert clients[0].closed
        async with candles._history_reader() as reader:
            assert reader._client is clients[1]
    assert all(c.closed for c in clients)


async def test_paired_history_reuses_first_returned_connection_and_shared_budget(
    chart_routes, monkeypatch
):
    candles, clients = chart_routes
    async with candles.chart_history_connections(max_idle=2):
        async with candles._history_reader() as slow:
            async with candles._history_reader() as fast:
                assert slow._client is not fast._client
                assert slow._rate_limit is fast._rate_limit
        assert len(clients) == 2 and all(not c.closed for c in clients)
        async with candles._history_reader() as daily:
            async with candles._history_reader() as weekly:
                assert daily._client is fast._client
                assert weekly._client is slow._client
                assert daily._rate_limit is weekly._rate_limit is slow._rate_limit
                async with candles._history_reader():
                    pass
        assert len(clients) == 3 and sum(not c.closed for c in clients) == 2
        direct = SimpleNamespace(proxy_detected=False, selected_proxy=None)
        monkeypatch.setattr(http_client_factory, "get_proxy_state", lambda: direct)
        async with candles._history_reader() as current:
            assert all(c.closed for c in clients[:3])
            assert current._client is clients[3] and "proxy" not in clients[3].kwargs
    assert all(c.closed for c in clients)


async def test_paired_history_closes_both_warm_connections(chart_routes):
    candles, clients = chart_routes
    async with candles.chart_history_connections(max_idle=2):
        async with candles._history_reader(), candles._history_reader():
            pass
        assert len(clients) == 2 and all(not c.closed for c in clients)
    assert all(c.closed for c in clients)


async def test_chart_deadlines_cancel_only_the_get_and_keep_the_same_cursor(
    chart_routes, routes, monkeypatch, caplog
):
    candles, clients = chart_routes
    _, _, _, _, sleep = routes
    # A zero deadline fires on the next event loop turn, without a timing race.
    monkeypatch.setattr(module, "_CHART_ATTEMPT_SECONDS", (0, 0, None))
    calls, cancelled, observed = [], [], []
    cursor = {"instId": "XANT-USDT", "bar": "1W", "after": "1767312000000"}

    async def checkpoint():
        ready = asyncio.Event()
        asyncio.get_running_loop().call_soon(ready.set)
        await ready.wait()

    async def send(url, *, params):
        assert cancelled == calls  # No abandoned GET runs beside its retry.
        calls.append(params.copy())
        if len(calls) <= 2:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(params.copy())
        await checkpoint()
        return response()

    async def observe(url, params, raw, stamp):
        await checkpoint()
        observed.append(params)

    async with candles.chart_history_connections(), candles._history_reader() as reader:
        monkeypatch.setattr(reader._client, "get", send)
        monkeypatch.setattr(reader._rate_limit, "acquire", AsyncMock(side_effect=checkpoint))
        monkeypatch.setattr(reader, "_observer", observe)
        async with asyncio.timeout(2):
            assert await reader._get(module.HISTORY_PATH, cursor) == {"code": "0", "data": []}
        assert reader._rate_limit.acquire.await_count == 3
    assert len(clients) == 1 and clients[0].closed
    assert clients[0].kwargs["proxy"] == "http://127.0.0.1:9999"
    assert calls == [cursor] * 3 and cancelled == [cursor] * 2 and observed == [cursor]
    assert [call.args for call in sleep.await_args_list] == [(0.25,), (0.5,)]
    assert caplog.text.count("chart=True continuation=True") == 2


@pytest.mark.parametrize("outcome", [429, 503, "50011"])
async def test_chart_rate_limits_keep_original_delays_and_attempt_cap(
    chart_routes, routes, outcome
):
    candles, _ = chart_routes
    _, _, requests, outcomes, sleep = routes
    limited = response(payload={"code": outcome}) if isinstance(outcome, str) else response(outcome)
    outcomes.extend([limited, limited, response()])
    async with candles.chart_history_connections(), candles._history_reader() as reader:
        reader._rate_limit.acquire = AsyncMock()
        await reader._get(module.HISTORY_PATH, {})
    assert len(requests) == 3
    assert [call.args for call in sleep.await_args_list] == [(1,), (2,)]


async def test_cancel_active_chart_get_discards_connection_without_retry(chart_routes, monkeypatch):
    candles, clients = chart_routes
    started = asyncio.Event()

    async def blocked(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    async with candles.chart_history_connections():
        with pytest.raises(asyncio.CancelledError):
            async with candles._history_reader() as reader:
                get = AsyncMock(side_effect=blocked)
                monkeypatch.setattr(reader._client, "get", get)
                task = asyncio.create_task(reader._get(module.HISTORY_PATH, {}))
                await asyncio.wait_for(started.wait(), timeout=2)
                task.cancel()
                await task
        assert get.await_count == 1 and clients[0].closed


@pytest.mark.parametrize("ticker", [False, True])
async def test_non_chart_reads_do_not_install_deadlines(routes, monkeypatch, ticker):
    from app.services.network.okx_connections import OKXPublicConnections

    _, _, _, outcomes, sleep = routes
    outcomes.extend([httpx.ConnectError("retry"), response()])
    pool = OKXPublicConnections()

    def unexpected(*args):
        pytest.fail("chart deadlines must not change ordinary readers")

    monkeypatch.setattr(module.asyncio, "timeout", unexpected)
    try:
        async with pool.reader(chart_history=ticker) as reader:
            reader._rate_limit.acquire = AsyncMock()
            await reader._get("/api/v5/market/ticker" if ticker else module.HISTORY_PATH, {})
    finally:
        await pool.aclose()
    assert [call.args for call in sleep.await_args_list] == [(1,)]


async def test_exhausted_chart_cursor_cannot_publish_a_truncated_window(
    chart_routes, routes, monkeypatch
):
    candles, clients = chart_routes
    _, _, requests, outcomes, sleep = routes
    instrument = SimpleNamespace(
        venue="OKX",
        instrument_id="xant-usdt",
        symbol="XANT-USDT",
        base_ccy="XANT",
        quote_ccy="USDT",
        settle_ccy="USDT",
        metadata_json={"okx": {"instId": "XANT-USDT", "product_type": "spot"}},
    )
    row = ["1767312000000", "100", "102", "98", "101", "2", "202", "202", "1"]
    outcomes.extend(
        [
            response(payload={"code": "0", "data": [row]}),
            httpx.TimeoutException("page deadline"),
            httpx.ConnectError("unreachable"),
            httpx.ReadTimeout("slow route"),
        ]
    )
    async with candles.chart_history_connections():
        monkeypatch.setattr(module.OKXResearchRateLimit, "acquire", AsyncMock())
        with pytest.raises(module.ResearchSourceError, match="okx_unavailable:ReadTimeout"):
            await candles.fetch_okx_spot_candles(instrument, "1d", 50, utc_daily=True)
        assert len(clients) == 1 and clients[0].closed
    assert [params.get("after") for _, params in requests] == [None] + [row[0]] * 3
    assert [call.args for call in sleep.await_args_list] == [(0.25,), (0.5,)]
