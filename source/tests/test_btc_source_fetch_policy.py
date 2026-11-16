"""Bounded refresh inputs and cancellation-safe sharing across page/sampler jobs."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from test_btc_native_oi_sampling import wire
from test_btc_source_backoff import network

from app.services.btc_derivatives.native_oi_inputs import collect_native_oi
from app.services.btc_derivatives.sources.adapters import PublicProviderAdapter
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY


def adapter(tmp_path, provider="deribit"):
    return PublicProviderAdapter(
        PROVIDER_REGISTRY[provider], SourceHttpClient(), LiveSourceCache(tmp_path / "cache")
    )


def endpoint(source, name):
    return next(e for e in source.spec.endpoints if e.name == name)


async def readers(source, expected):
    for _ in range(100):
        if sum(f.readers for f in source._flights.values()) == expected:
            return
        await asyncio.sleep(0)
    raise AssertionError("expected fetch subscribers did not arrive")


def test_registry_separates_volatile_inputs_from_catalogue_and_history_ttls():
    bounded = {
        (p, e.name)
        for p, spec in PROVIDER_REGISTRY.items()
        for e in spec.endpoints
        if not e.force_refresh
    }
    assert len(bounded) == 11
    for spec in PROVIDER_REGISTRY.values():
        for e in spec.endpoints:
            if e.capability == "history" or e.name in {
                "instruments",
                "option_instruments",
                "funding_info",
            }:
                assert not e.force_refresh and e.ttl_seconds > 0
            else:
                assert e.force_refresh
    assert (
        next(
            e for e in PROVIDER_REGISTRY["binance_futures"].endpoints if e.name == "funding_info"
        ).ttl_seconds
        == 60
    )


@pytest.mark.parametrize(
    "provider,name,body",
    [
        ("deribit", "instruments", {"result": []}),
        ("bybit", "paired_oi_1h", {"retCode": 0, "result": {"list": []}}),
        ("binance_futures", "funding_history", []),
        ("binance_futures", "funding_info", []),
    ],
)
@pytest.mark.asyncio
async def test_page_force_keeps_valid_bounded_cache_and_original_receipt(
    tmp_path, monkeypatch, provider, name, body
):
    calls = network(monkeypatch, lambda r: pytest.fail("fresh bounded input should not hit HTTP"))
    source = adapter(tmp_path, provider)
    clock = source.cache.write_raw(provider, name, body)
    path = source.cache.raw_root / provider / f"{name}.json"
    before = path.read_bytes()
    result = await source._fetch(endpoint(source, name), force=True)
    assert result == (body, 0, None, clock)
    assert path.read_bytes() == before and calls == []
    assert source.http.state(provider).last_attempt_at is None and not source._flights


@pytest.mark.parametrize("reason", ["expired", "invalid"])
@pytest.mark.asyncio
async def test_bounded_expired_or_invalid_input_fetches_and_validates(
    tmp_path, monkeypatch, reason
):
    source = adapter(tmp_path)
    e = endpoint(source, "instruments")
    source.cache._write(
        source.cache.raw_root / "deribit/instruments.json",
        {
            "fetched_at": (
                datetime.now(timezone.utc) - timedelta(hours=7)
                if reason == "expired"
                else datetime.now(timezone.utc)
            ).isoformat(),
            "payload": {"result": []} if reason == "expired" else {"error": {"code": -1}},
        },
    )
    calls = network(monkeypatch, lambda r: httpx.Response(200, json={"result": [{"new": True}]}))
    payload, _, error, clock = await source._fetch(e, force=True)
    assert payload == {"result": [{"new": True}]} and error is None and clock.tzinfo
    assert len(calls) == 1 and not source._flights


@pytest.mark.asyncio
async def test_volatile_force_and_explicit_diagnostic_reach_http_but_not_through_guard(
    tmp_path, monkeypatch
):
    source = adapter(tmp_path)
    calls = network(monkeypatch, lambda r: httpx.Response(200, json={"result": []}))
    for name in ["future_book", "instruments"]:
        source.cache.write_raw("deribit", name, {"result": [{"old": True}]})
    assert (await source._fetch(endpoint(source, "future_book"), force=True))[0] == {"result": []}
    assert (await source._fetch(endpoint(source, "instruments"), force=True, diagnostic=True))[
        0
    ] == {"result": []}
    assert len(calls) == 2
    source.http.backoff.defer("deribit", None, reason="HTTP_429", seconds=120)
    assert (await source._fetch(endpoint(source, "instruments"), force=True))[2] is None
    assert (
        "HTTP_429"
        in (await source._fetch(endpoint(source, "instruments"), force=True, diagnostic=True))[2]
    )
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_concurrent_mixed_force_requests_share_one_wire_and_cache_receipt(
    tmp_path, monkeypatch
):
    source = adapter(tmp_path)
    started, release = asyncio.Event(), asyncio.Event()

    async def response(request):
        started.set()
        await release.wait()
        return httpx.Response(200, json={"result": []})

    calls = network(monkeypatch, response)
    e = endpoint(source, "future_book")
    tasks = [asyncio.create_task(source._fetch(e, force=bool(i % 2))) for i in range(20)]
    await asyncio.wait_for(started.wait(), 1)
    await readers(source, 20)
    release.set()
    results = await asyncio.gather(*tasks)
    assert len(calls) == 1 and all(r == results[0] for r in results)
    assert results[0][2] is None and not source._flights
    assert source.cache.read_raw_with_clock("deribit", "future_book", 60)[1] == results[0][3]


@pytest.mark.asyncio
async def test_cancel_one_reader_does_not_abort_the_other(tmp_path, monkeypatch):
    source = adapter(tmp_path)
    started, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def response(request):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return httpx.Response(200, json={"result": []})

    calls = network(monkeypatch, response)
    tasks = [
        asyncio.create_task(source._fetch(endpoint(source, "future_book"), force=True))
        for _ in range(2)
    ]
    await asyncio.wait_for(started.wait(), 1)
    await readers(source, 2)
    tasks[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await tasks[0]
    assert not cancelled.is_set()
    release.set()
    assert (await tasks[1])[2] is None
    assert len(calls) == 1 and not source._flights


@pytest.mark.asyncio
async def test_last_reader_cancel_reaps_wire_without_cache_and_next_job_can_retry(
    tmp_path, monkeypatch
):
    source = adapter(tmp_path)
    started, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def response(request):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return httpx.Response(200, json={"result": []})

    calls = network(monkeypatch, response)
    e = endpoint(source, "future_book")
    task = asyncio.create_task(source._fetch(e, force=True))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set() and not source._flights
    assert source.cache.read_raw("deribit", e.name, 60) is None
    release.set()
    assert (await source._fetch(e, force=True))[2] is None and len(calls) == 2


@pytest.mark.asyncio
async def test_different_query_identity_is_not_coalesced(tmp_path, monkeypatch):
    source = adapter(tmp_path)
    calls = network(monkeypatch, lambda r: httpx.Response(200, json={"result": []}))
    e = endpoint(source, "future_book")
    await asyncio.gather(
        source._fetch(e, force=True),
        source._fetch(replace(e, params={"currency": "ETH"}), force=True),
    )
    assert len(calls) == 2 and not source._flights


@pytest.mark.asyncio
async def test_shared_failure_is_not_empty_success_or_cached_and_guard_blocks_retries(
    tmp_path, monkeypatch
):
    source = adapter(tmp_path)
    release = asyncio.Event()

    async def response(request):
        await release.wait()
        return httpx.Response(429, headers={"Retry-After": "60"}, json={})

    calls = network(monkeypatch, response)
    e = endpoint(source, "future_book")
    tasks = [asyncio.create_task(source._fetch(e, force=True)) for _ in range(5)]
    await readers(source, 5)
    release.set()
    results = await asyncio.gather(*tasks)
    assert len(calls) == 1 and all(r[0] is None and "HTTP_429" in r[2] for r in results)
    assert (await source._fetch(e, force=True))[0] is None and len(calls) == 1
    assert source.cache.read_raw("deribit", e.name, 60) is None and not source._flights


@pytest.mark.asyncio
async def test_page_collection_and_native_sampler_share_actual_packet(tmp_path, monkeypatch):
    source = adapter(tmp_path, "hyperliquid")
    release = asyncio.Event()
    raw = wire("hyperliquid", "meta_and_contexts", datetime.now(timezone.utc))

    async def response(request):
        await release.wait()
        return httpx.Response(200, json=raw)

    calls = network(monkeypatch, response)
    full = asyncio.create_task(source.collect(force=True))
    native = asyncio.create_task(collect_native_oi(source))
    await readers(source, 2)
    release.set()
    full, (rows, errors) = await asyncio.gather(full, native)
    assert len(calls) == 1 and len(full.perps) == len(rows) == 1 and not errors
    assert full.perps[0].field_timestamps["native_oi_received_at"] == rows[0].collected_at
    assert not source._flights
