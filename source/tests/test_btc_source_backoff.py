"""A blocked source must not be retried by force, siblings, restarts or cache reads."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import format_datetime

import httpx
import pytest

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope, NormalizedPerpSnapshot
from app.services.btc_derivatives.sources import http as source_http
from app.services.btc_derivatives.sources.adapters import PublicProviderAdapter
from app.services.btc_derivatives.sources.backoff import SourceBackoff, SourceDeferred, retry_after
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.registry import EndpointSpec, ProviderSpec

NOW = datetime(2026, 10, 29, 12, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def spec(key="binance_futures"):
    return ProviderSpec(key, key, "https://source.test", ("perps",), ())


def endpoint(name="ticker"):
    return EndpointSpec(name, "perps", "GET", "/" + name, 60)


def network(monkeypatch, handler):
    calls = []

    async def wrapped(request):
        calls.append(request.url.path)
        value = handler(request)
        return await value if hasattr(value, "__await__") else value

    monkeypatch.setattr(
        source_http,
        "client_for_source",
        lambda *a, **k: httpx.AsyncClient(transport=httpx.MockTransport(wrapped)),
    )
    return calls


@pytest.mark.parametrize(
    "header,expected",
    [
        ("120", NOW + timedelta(seconds=120)),
        (format_datetime(NOW + timedelta(minutes=5), usegmt=True), NOW + timedelta(minutes=5)),
        ("-1", None),
        ("garbage", None),
        ("9" * 79, None),
    ],
)
def test_retry_after_accepts_valid_seconds_or_http_utc_date(header, expected):
    assert retry_after(header, NOW) == expected


@pytest.mark.asyncio
async def test_rate_limit_has_one_attempt_and_force_cannot_bypass_persisted_deadline(
    tmp_path, monkeypatch
):
    clock = Clock()
    monkeypatch.setattr(source_http, "utc_now", clock)
    calls = network(
        monkeypatch,
        lambda r: httpx.Response(429, headers={"Retry-After": "120"}, json={"code": -1003}),
    )
    path = tmp_path / "control.json"
    guard = SourceBackoff(path, clock=clock)
    client = SourceHttpClient(backoff=guard)
    with pytest.raises(SourceDeferred, match="HTTP_429"):
        await client.request(spec(), endpoint(), force=True)
    assert calls == ["/ticker"]
    before = path.read_bytes()
    clock.now += timedelta(seconds=10)
    with pytest.raises(SourceDeferred):
        await client.request(spec(), endpoint("other"), force=True)
    assert client.state("binance_futures").last_attempt_at == NOW
    restarted = SourceHttpClient(backoff=SourceBackoff(path, clock=clock))
    with pytest.raises(SourceDeferred):
        await restarted.request(spec(), endpoint(), force=True)
    assert len(calls) == 1 and path.read_bytes() == before
    assert guard.active("binance_futures").until == NOW + timedelta(seconds=120)


@pytest.mark.asyncio
async def test_binance_absolute_ban_deadline_wins_over_shorter_retry_after(monkeypatch):
    clock = Clock()
    until = NOW + timedelta(hours=3)
    message = f"IP banned until {int(until.timestamp() * 1000)}."
    calls = network(
        monkeypatch,
        lambda r: httpx.Response(
            418, headers={"Retry-After": "60"}, json={"code": -1003, "msg": message}
        ),
    )
    guard = SourceBackoff(clock=clock)
    with pytest.raises(SourceDeferred):
        await SourceHttpClient(backoff=guard).request(spec(), endpoint(), force=True)
    assert guard.active("binance_futures").until == until and len(calls) == 1


@pytest.mark.parametrize(
    "provider,body,scope",
    [
        ("binance_futures", {"code": -1003}, "provider"),
        ("bybit", {"retCode": 10006}, "provider"),
        ("bybit", {"retCode": 10009}, "provider"),
        ("deribit", {"error": {"code": 10028}}, "provider"),
        ("okx", {"code": "50011"}, "endpoint"),
    ],
)
@pytest.mark.asyncio
async def test_http_200_business_rate_limits_are_not_success(provider, body, scope, monkeypatch):
    calls = network(monkeypatch, lambda r: httpx.Response(200, json=body))
    guard = SourceBackoff(clock=Clock())
    client = SourceHttpClient(backoff=guard)
    with pytest.raises(SourceDeferred, match="business_limit"):
        await client.request(spec(provider), endpoint(), force=True)
    assert len(calls) == 1 and client.state(provider).last_success_at is None
    assert bool(guard.active(provider)) == (scope == "provider")
    assert bool(guard.active(provider, "ticker"))


@pytest.mark.asyncio
async def test_bybit_verified_reset_header_sets_next_attempt_not_success(monkeypatch):
    until = NOW + timedelta(seconds=5)
    network(
        monkeypatch,
        lambda r: httpx.Response(
            200,
            headers={"X-Bapi-Limit-Reset-Timestamp": str(int(until.timestamp() * 1000))},
            json={"retCode": 10006},
        ),
    )
    guard = SourceBackoff(clock=Clock())
    with pytest.raises(SourceDeferred):
        await SourceHttpClient(backoff=guard).request(spec("bybit"), endpoint())
    assert guard.active("bybit").until == until


@pytest.mark.asyncio
async def test_waiting_siblings_recheck_guard_after_semaphore(monkeypatch):
    calls = network(
        monkeypatch, lambda r: httpx.Response(429, headers={"Retry-After": "90"}, json={})
    )
    client = SourceHttpClient(provider_concurrency=1)
    results = await asyncio.gather(
        *(client.request(spec(), endpoint(str(i)), force=True) for i in range(5)),
        return_exceptions=True,
    )
    assert len(calls) == 1 and all(isinstance(r, SourceDeferred) for r in results)


@pytest.mark.asyncio
async def test_inflight_success_cannot_erase_another_endpoints_restriction(monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        if request.url.path == "/good":
            started.set()
            await release.wait()
            return httpx.Response(200, json={"value": 1})
        return httpx.Response(429, headers={"Retry-After": "120"}, json={})

    calls = network(monkeypatch, handler)
    guard = SourceBackoff(clock=Clock())
    client = SourceHttpClient(backoff=guard)
    good = asyncio.create_task(client.request(spec(), endpoint("good")))
    await asyncio.wait_for(started.wait(), 1)
    with pytest.raises(SourceDeferred):
        await client.request(spec(), endpoint("limited"), force=True)
    release.set()
    assert (await good)[0] == {"value": 1}
    assert guard.active("binance_futures").until == NOW + timedelta(seconds=120)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_expired_guard_allows_one_recovery_probe_and_releases_after_cancel(monkeypatch):
    clock = Clock()
    guard = SourceBackoff(clock=clock)
    guard.defer("binance_futures", None, reason="HTTP_429", seconds=10)
    clock.now += timedelta(seconds=11)
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        started.set()
        if request.url.path == "/probe":
            await release.wait()
        return httpx.Response(200, json={})

    calls = network(monkeypatch, handler)
    client = SourceHttpClient(backoff=guard)
    probe = asyncio.create_task(client.request(spec(), endpoint("probe"), force=True))
    await asyncio.wait_for(started.wait(), 1)
    with pytest.raises(SourceDeferred, match="recovery_in_progress"):
        await client.request(spec(), endpoint("other"), force=True)
    probe.cancel()
    with pytest.raises(asyncio.CancelledError):
        await probe
    assert not guard._recovering
    await client.request(spec(), endpoint("other"), force=True)
    assert calls == ["/probe", "/other"] and guard.active("binance_futures") is None


@pytest.mark.asyncio
async def test_transient_endpoint_failure_retries_twice_then_defers_only_that_path(monkeypatch):
    calls = network(
        monkeypatch,
        lambda r: (
            httpx.Response(503, json={}) if r.url.path == "/bad" else httpx.Response(200, json={})
        ),
    )

    async def no_sleep(*args):
        return None

    monkeypatch.setattr(source_http.asyncio, "sleep", no_sleep)
    guard = SourceBackoff(clock=Clock())
    client = SourceHttpClient(backoff=guard)
    with pytest.raises(RuntimeError):
        await client.request(spec(), endpoint("bad"), force=True)
    await client.request(spec(), endpoint("good"), force=True)
    with pytest.raises(SourceDeferred):
        await client.request(spec(), endpoint("bad"), force=True)
    assert calls == ["/bad", "/bad", "/good"]
    assert guard.active("binance_futures") is None
    assert "bad" in guard.endpoints("binance_futures")


@pytest.mark.asyncio
async def test_server_503_retry_after_is_not_retried_in_the_same_burst(monkeypatch):
    calls = network(
        monkeypatch, lambda r: httpx.Response(503, headers={"Retry-After": "300"}, json={})
    )
    client = SourceHttpClient(backoff=SourceBackoff(clock=Clock()))
    with pytest.raises(SourceDeferred, match="HTTP_503"):
        await client.request(spec(), endpoint(), force=True)
    assert len(calls) == 1 and not client.backoff.active("binance_futures")


@pytest.mark.asyncio
async def test_empty_transport_error_keeps_provider_endpoint_and_exception_type(monkeypatch):
    def handler(request):
        raise httpx.ConnectTimeout("")

    calls = network(monkeypatch, handler)

    async def no_sleep(*_):
        return None

    monkeypatch.setattr(source_http.asyncio, "sleep", no_sleep)
    client = SourceHttpClient()
    with pytest.raises(RuntimeError, match="binance_futures/ticker: ConnectTimeout"):
        await client.request(spec(), endpoint(), force=True)
    assert len(calls) == 2 and "ConnectTimeout" in client.state("binance_futures").last_error


@pytest.mark.asyncio
async def test_cached_read_during_ban_does_not_advance_network_clock(tmp_path, monkeypatch):
    calls = network(monkeypatch, lambda r: httpx.Response(200, json={}))
    cache = LiveSourceCache(tmp_path / "cache")
    cache.write_raw("binance_futures", "premium_index", {"value": "from-cache"})
    client = SourceHttpClient()
    client.backoff.defer("binance_futures", None, reason="HTTP_418", seconds=3600)
    adapter = PublicProviderAdapter(spec(), client, cache)
    payload, latency, error, _ = await adapter._fetch(endpoint("premium_index"), force=False)
    assert payload == {"value": "from-cache"} and latency == 0 and error is None
    assert calls == [] and client.state("binance_futures").last_attempt_at is None


@pytest.mark.asyncio
async def test_business_error_envelope_never_updates_source_success_or_raw_cache(
    tmp_path, monkeypatch
):
    calls = network(monkeypatch, lambda r: httpx.Response(200, json={"error": {"code": -32602}}))
    cache = LiveSourceCache(tmp_path / "cache")
    guard = SourceBackoff()
    client = SourceHttpClient(backoff=guard)
    adapter = PublicProviderAdapter(spec("deribit"), client, cache)
    payload, _, error, _ = await adapter._fetch(endpoint("future_book"), force=True)
    assert payload is None and error == "provider_response_unavailable"
    assert client.state("deribit").last_success_at is None
    assert guard.active("deribit", "future_book") is not None and len(calls) == 1
    assert cache.read_raw("deribit", "future_book", 60) is None


@pytest.mark.asyncio
async def test_corrupt_guard_fails_closed_and_can_read_a_repaired_state(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text("broken", "utf-8")
    calls = network(monkeypatch, lambda r: httpx.Response(200, json={}))
    guard = SourceBackoff(path)
    client = SourceHttpClient(backoff=guard)
    with pytest.raises(SourceDeferred, match="state_unreadable"):
        await client.request(spec(), endpoint(), force=True)
    assert not calls and path.read_text("utf-8") == "broken"
    path.write_text(json.dumps({"version": "source-backoff.v1", "records": []}), "utf-8")
    await client.request(spec(), endpoint(), force=True)
    assert len(calls) == 1


def test_legacy_deadline_import_is_once_and_old_failures_do_not_become_new_bans(tmp_path):
    clock = Clock()
    health = tmp_path / "health.json"
    until = NOW + timedelta(hours=2)
    health.write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "provider": "binance_futures",
                        "last_error": "permanent HTTP 418: banned until "
                        f"{int(until.timestamp() * 1000)}",
                    },
                    {
                        "provider": "bybit",
                        "last_error": "permanent HTTP 403",
                        "last_attempt_at": (NOW - timedelta(days=1)).isoformat(),
                    },
                ]
            }
        ),
        "utf-8",
    )
    path = tmp_path / "state.json"
    guard = SourceBackoff(path, clock=clock, legacy_health_path=health)
    with pytest.raises(SourceDeferred):
        guard.check("binance_futures", "ticker")
    assert guard.active("binance_futures").until == until
    assert guard.active("bybit") is None
    clock.now = until + timedelta(seconds=1)
    guard.succeeded("binance_futures", "ticker")
    restored = SourceBackoff(path, clock=clock, legacy_health_path=health)
    restored.check("binance_futures", "ticker")
    assert restored.active("binance_futures") is None


def test_structured_health_deadlines_are_restored_without_an_error_string(tmp_path):
    path, health = tmp_path / "state.json", tmp_path / "health.json"
    health.write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "provider": "okx",
                        "last_error": None,
                        "retry_after_at": (NOW + timedelta(hours=2)).isoformat(),
                        "endpoint_retry_after": {
                            "open_interest": (NOW + timedelta(hours=3)).isoformat()
                        },
                    }
                ]
            }
        ),
        "utf-8",
    )
    guard = SourceBackoff(path, clock=Clock(), legacy_health_path=health)
    with pytest.raises(SourceDeferred):
        guard.check("okx", "open_interest")
    restored = SourceBackoff(path, clock=Clock())
    assert restored.active("okx").until == NOW + timedelta(hours=2)
    assert restored.active("okx", "open_interest").until == NOW + timedelta(hours=3)


def test_persistence_failure_does_not_erase_the_in_memory_restriction(
    tmp_path, monkeypatch, caplog
):
    def fail(*_):
        raise PermissionError("verification write denied")

    monkeypatch.setattr(LiveSourceCache, "_write", fail)
    guard = SourceBackoff(tmp_path / "state.json", clock=Clock())
    guard.defer("okx", None, reason="HTTP_429", seconds=120)
    with pytest.raises(SourceDeferred):
        guard.check("okx", "open_interest")
    assert "in-memory restriction retained" in caplog.text


def test_health_read_preserves_market_cache_and_reports_platform_and_endpoint_deadlines(tmp_path):
    cache = LiveSourceCache(tmp_path / "cache")
    cache.write_health([{"provider": "okx", "status": "ok", "endpoint_success": 2}])
    before = cache.health_path.read_bytes()
    guard = SourceBackoff(clock=Clock())
    guard.defer("okx", "open_interest", reason="HTTP_503", seconds=30)
    guard.defer("binance_futures", None, reason="HTTP_418", seconds=3600)
    collector = LiveCollector(cache=cache, http=SourceHttpClient(backoff=guard))
    statuses = {s.provider: s for s in collector.statuses()}
    assert statuses["okx"].status == "partial"
    assert statuses["okx"].endpoint_retry_after == {"open_interest": NOW + timedelta(seconds=30)}
    assert statuses["binance_futures"].status == "circuit_open"
    assert statuses["binance_futures"].retry_after_at == NOW + timedelta(hours=1)
    assert cache.health_path.read_bytes() == before


@pytest.mark.asyncio
async def test_generic_circuit_and_exact_json_decimal_survive_new_guard(monkeypatch):
    calls = network(
        monkeypatch, lambda r: httpx.Response(200, content=b'{"p":0.123456789123456789}')
    )
    client = SourceHttpClient(failure_threshold=1)
    client.record_failure("binance_futures", "timeout")
    with pytest.raises(RuntimeError, match="circuit open"):
        await client.request(spec(), endpoint(), force=True)
    assert not calls
    fresh = SourceHttpClient()
    payload, _, status = await fresh.request(spec(), endpoint(), decimal_json=True)
    assert status == 200 and payload["p"] == Decimal("0.123456789123456789")


@pytest.mark.asyncio
async def test_blocked_collection_preserves_same_contract_lkg_and_original_market_time(
    tmp_path, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    calls = network(monkeypatch, lambda r: httpx.Response(200, json={}))
    cache = LiveSourceCache(tmp_path / "cache")
    guard = SourceBackoff()
    client = SourceHttpClient(backoff=guard)
    collector = LiveCollector(cache=cache, http=client)
    before = datetime.now(timezone.utc) - timedelta(minutes=5)
    old = NormalizedPerpSnapshot(
        provider="binance_futures",
        instrument="BTCUSDT",
        mark_price="100",
        native_open_interest="10",
        native_oi_unit="BTC",
        open_interest_usd="1000",
        normalization_version="futures-oi.v2",
        provider_timestamp=before,
        collected_at=before,
    )
    cache.write_snapshot(
        LiveSnapshotEnvelope(snapshot_state="live", data_timestamp=before, perps=[old]).model_dump(
            mode="json"
        )
    )
    guard.defer("binance_futures", None, reason="HTTP_418", seconds=3600)
    one = ProviderSpec(
        "binance_futures", "Binance", "https://source.test", ("perps",), (endpoint(),)
    )
    collector.adapters = {"binance_futures": PublicProviderAdapter(one, client, cache)}
    result = await collector.collect(force=True)
    assert not calls and result.snapshot_state == "stale" and result.data_timestamp == before
    assert result.perps[0].mark_price == 100 and result.perps[0].open_interest_usd is None
    assert result.perps[0].native_open_interest is None
    assert result.perps[0].provider_timestamp == before and result.perps[0].retained_fields
    health = next(s for s in result.source_status if s.provider == "binance_futures")
    assert health.status == "circuit_open" and health.backoff_reason == "HTTP_418"
    assert collector.archive.list_partitions() == []
