"""Public-client HTTP contract checks using bounded recorded fixtures."""

import json

import httpx
import pytest
from test_coinmetrics_parser import NOW, REFERENCE, ROWS

from app.integrations.coinmetrics_parser import CoinMetricsSourceError
from app.integrations.coinmetrics_research import CoinMetricsClient, RequestBudget


@pytest.mark.asyncio
async def test_public_requests_capture_originals_and_never_send_keys_or_extra_assets():
    captured, requests = [], []

    def handler(request):
        requests.append(request)
        assert request.url.host == "community-api.coinmetrics.io"
        assert set(request.headers).isdisjoint({"authorization", "coinglass-api-key"})
        if "reference-data" in request.url.path:
            return httpx.Response(200, json=REFERENCE)
        assert request.url.params["assets"] == "btc"
        assert request.url.params["frequency"] == "1d"
        assert request.url.params["metrics"] == "FlowInExNtv,FlowOutExNtv"
        assert "api_key" not in request.url.params
        return httpx.Response(200, json={"data": [r for r in ROWS if r["asset"] == "btc"]})

    async def observe(path, params, response, received_at):
        captured.append((path, dict(params), response.content, received_at))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        api = CoinMetricsClient(
            client=client, observer=observe, clock=lambda: NOW, budget=RequestBudget(spacing=0)
        )
        parsed = await api.flows("BTC")
    assert len(parsed) == 2 and len(captured) == len(requests) == 2
    assert json.loads(captured[0][2]) == REFERENCE
    assert all(fact.available_at == NOW and fact.asset == "BTC" for fact, _ in parsed)


@pytest.mark.parametrize(
    "defect", ["auth", "pagination", "duplicate", "empty", "wrong_asset", "redirect"]
)
@pytest.mark.asyncio
async def test_failures_are_explicit_and_no_untrusted_page_or_redirect_is_followed(defect):
    seen, captures = [], []

    def handler(request):
        seen.append(request.url)
        assert request.url.host == "community-api.coinmetrics.io"
        if defect == "auth":
            return httpx.Response(403, json={"error": {"type": "forbidden"}})
        if defect == "redirect":
            return httpx.Response(302, headers={"location": "https://example.com/steal"})
        if "reference-data" in request.url.path:
            return httpx.Response(200, json=REFERENCE)
        rows = [r for r in ROWS if r["asset"] == "btc"]
        body = {"data": rows}
        if defect == "pagination":
            body["next_page_url"] = "https://example.com/another-page"
        if defect == "duplicate":
            body["data"] = rows + rows[:1]
        if defect == "empty":
            body["data"] = []
        if defect == "wrong_asset":
            body["data"] = [r for r in ROWS if r["asset"] == "eth"]
        return httpx.Response(200, json=body)

    async def observe(*args):
        captures.append(args)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        api = CoinMetricsClient(
            client=client, observer=observe, clock=lambda: NOW, budget=RequestBudget(spacing=0)
        )
        with pytest.raises(CoinMetricsSourceError):
            await api.flows("BTC")
    assert len(captures) == len(seen) == (1 if defect in {"auth", "redirect"} else 2)


@pytest.mark.asyncio
async def test_request_budget_reserves_spaced_slots_without_binding_a_global_event_loop():
    delays = []

    async def sleep(delay):
        delays.append(delay)

    budget = RequestBudget(clock=lambda: 100, sleep=sleep)
    for _ in range(4):
        await budget.acquire()
    assert delays == pytest.approx([0.8, 1.6, 2.4])
