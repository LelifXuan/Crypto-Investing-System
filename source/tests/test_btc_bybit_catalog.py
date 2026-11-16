"""Complete catalogue pages, original metadata clocks and independent quote units."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_btc_option_iv import quote

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_option_currency import project_cached_option_currency
from app.services.btc_derivatives.sources.adapters import PublicProviderAdapter
from app.services.btc_derivatives.sources.bybit_catalog import (
    CATALOG_VERSION,
    CURRENCY_REFRESH_REASON,
    CURRENCY_VERSION,
    complete_catalog,
    currency_coverage,
    fetch_catalog,
    quarantine_cached_currency,
)
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.normalizer import normalize_bybit_options
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

PROVIDER = PROVIDER_REGISTRY["bybit"]
ENDPOINT = next(e for e in PROVIDER.endpoints if e.name == "option_instruments")
NOW = datetime(2026, 10, 30, tzinfo=timezone.utc)


def instrument(strike=80000, **updates):
    return {
        "symbol": f"BTC-27NOV26-{strike}-C-USDT",
        "baseCoin": "BTC",
        "quoteCoin": "USDT",
        "settleCoin": "USDT",
        **updates,
    }


def page(rows, cursor=""):
    return {
        "retCode": 0,
        "result": {"category": "option", "list": rows, "nextPageCursor": cursor},
        "time": 1793318400000,
    }


class Http:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    async def request(self, provider, endpoint, **kwargs):
        self.calls.append((provider, endpoint, kwargs))
        payload = self.pages.pop(0)
        if isinstance(payload, Exception):
            raise payload
        return payload, 2, 200


@pytest.mark.asyncio
async def test_pages_are_one_catalogue_with_full_identity_and_original_fields():
    rows = [instrument(n) for n in range(1000)]
    http = Http([page(rows, "cursor-a"), page([rows[-1], instrument(1000)])])
    combined, latency = await fetch_catalog(http, PROVIDER, ENDPOINT, force=True)
    assert complete_catalog(combined) and len(combined["result"]["list"]) == 1001
    assert combined["result"]["list"][:1000] == rows
    assert (
        combined["_catalog"]["version"] == CATALOG_VERSION
        and len(combined["_catalog"]["pages"]) == 2
    )
    assert latency == 4
    first, second = [call[1] for call in http.calls]
    assert first.params == {"category": "option", "baseCoin": "BTC", "limit": "1000"}
    assert second.params == {**first.params, "cursor": "cursor-a"}
    assert first.name == second.name == ENDPOINT.name and not ENDPOINT.force_refresh
    assert all(call[2]["decimal_json"] and call[2]["payload_validator"] for call in http.calls)


@pytest.mark.parametrize(
    "updates",
    [
        {"retCode": "0"},
        {"retCode": 10001},
        {"result": {"category": "linear", "list": []}},
        {"result": {"category": "option", "list": [instrument(baseCoin="ETH")]}},
        {"result": {"category": "option", "list": [], "nextPageCursor": None}},
    ],
)
@pytest.mark.asyncio
async def test_invalid_catalogue_never_becomes_an_empty_success(updates):
    with pytest.raises(ValueError, match="catalog_invalid"):
        await fetch_catalog(Http([{**page([]), **updates}]), PROVIDER, ENDPOINT, force=True)


@pytest.mark.asyncio
async def test_cursor_cycle_conflict_and_page_limit_are_bounded():
    for pages, reason in [
        ([page([instrument()], "a"), page([instrument(81000)], "a")], "cursor_cycle"),
        ([page([instrument()], "a"), page([instrument(quoteCoin="USDC")])], "conflicting_symbol"),
        ([page([instrument(n)], str(n)) for n in range(8)], "page_limit"),
    ]:
        with pytest.raises(ValueError, match=reason):
            await fetch_catalog(Http(pages), PROVIDER, ENDPOINT, force=True)


@pytest.mark.asyncio
async def test_partial_first_page_cache_is_replaced_only_by_complete_catalogue(tmp_path):
    cache = LiveSourceCache(tmp_path)
    cache.write_raw("bybit", ENDPOINT.name, page([instrument()], "next"))
    http = Http([page([instrument()], "next"), page([instrument(81000)])])
    adapter = PublicProviderAdapter(PROVIDER, http, cache)
    payload, _, error, clock = await adapter._fetch(ENDPOINT, force=True)
    assert error is None and complete_catalog(payload) and len(http.calls) == 2
    before = (cache.raw_root / "bybit" / f"{ENDPOINT.name}.json").read_bytes()
    again, latency, error, same_clock = await adapter._fetch(ENDPOINT, force=True)
    assert latency == 0 and error is None and again == payload and same_clock == clock
    assert (
        len(http.calls) == 2
        and (cache.raw_root / "bybit" / f"{ENDPOINT.name}.json").read_bytes() == before
    )


@pytest.mark.asyncio
async def test_failed_page_does_not_overwrite_complete_lkg(tmp_path):
    cache = LiveSourceCache(tmp_path)
    prior, _ = await fetch_catalog(Http([page([instrument()])]), PROVIDER, ENDPOINT, force=True)
    cache.write_raw("bybit", ENDPOINT.name, prior)
    path = cache.raw_root / "bybit" / f"{ENDPOINT.name}.json"
    before = path.read_bytes()
    adapter = PublicProviderAdapter(
        PROVIDER, Http([page([instrument()], "next"), RuntimeError("source deferred")]), cache
    )
    payload, _, error, _ = await adapter._fetch(ENDPOINT, force=True, diagnostic=True)
    assert payload is None and "source deferred" in error and path.read_bytes() == before


@pytest.mark.asyncio
async def test_shared_pagination_and_cancellation_keep_the_real_request_owned(tmp_path):
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Waiting(Http):
        async def request(self, provider, endpoint, **kwargs):
            if not self.calls:
                return await super().request(provider, endpoint, **kwargs)
            self.calls.append((provider, endpoint, kwargs))
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return page([instrument(81000)]), 1, 200

    http = Waiting([page([instrument()], "next")])
    adapter = PublicProviderAdapter(PROVIDER, http, LiveSourceCache(tmp_path))
    first = asyncio.create_task(adapter._fetch(ENDPOINT, force=True))
    await entered.wait()
    second = asyncio.create_task(adapter._fetch(ENDPOINT, force=True))
    await asyncio.sleep(0)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    assert not cancelled.is_set()
    second.cancel()
    await asyncio.gather(second, return_exceptions=True)
    assert cancelled.is_set() and not adapter._flights and not adapter.cache.raw_root.exists()


def ticker(**updates):
    return {
        "symbol": instrument()["symbol"],
        "markPrice": "1000",
        "underlyingPrice": "80000",
        "markIv": "0.5",
        **updates,
    }


def test_quote_currency_and_settlement_are_independent_and_metadata_clock_is_preserved():
    rows = normalize_bybit_options([instrument(settleCoin="USDC")], [ticker()], metadata_at=NOW)
    row = rows[0]
    assert row.premium_currency == "USDT" and row.settlement_currency == "USDC"
    assert (
        row.premium_currency_source == "option_instruments.quoteCoin"
        and row.premium_metadata_at == NOW
    )
    assert row.mark_price == 1000 and currency_coverage(rows)["currencies"] == ["USDT"]
    assert currency_coverage(rows)["status"] == "verified"


@pytest.mark.parametrize(
    "instruments",
    [
        [],
        [instrument(quoteCoin=None)],
        [instrument(baseCoin="ETH")],
        [instrument(quoteCoin="USDC")],
        [instrument(quoteCoin="USD")],
        [instrument(quoteCoin=[])],
        [instrument(quoteCoin={})],
    ],
)
def test_missing_or_conflicting_metadata_does_not_guess_usdc(instruments):
    row = normalize_bybit_options(instruments, [ticker()])[0]
    assert row.premium_currency is None and row.premium_currency_source is None
    assert row.native_mark == 1000 and row.mark_price is None and row.iv == 0.5
    assert currency_coverage([row])["status"] == "missing"


def test_legacy_normalized_metadata_is_withdrawn_without_losing_prices_or_iv():
    row = quote("bybit").model_copy(
        update={"premium_currency": "USDC", "premium_currency_source": None}
    )
    envelope = LiveSnapshotEnvelope(snapshot_state="live", options=[row])
    before = (row.mark_price, row.native_mark, row.iv)
    quarantine_cached_currency(envelope)
    assert row.premium_currency is None and envelope.snapshot_state == "stale"
    assert CURRENCY_REFRESH_REASON in envelope.missing_reasons
    assert (row.mark_price, row.native_mark, row.iv) == before
    quarantine_cached_currency(envelope)
    assert envelope.missing_reasons == [CURRENCY_REFRESH_REASON]


def test_published_currency_projection_is_read_only_and_preserves_all_market_axes():
    payload = {
        "snapshot_state": "live",
        "data_quality": {"primary_option_provider": "bybit"},
        "options": {"metrics": {"retained": 123}},
        "joint_analysis": {"market_state": "balanced"},
    }
    original = deepcopy(payload)
    projected, changed = project_cached_option_currency(payload)
    assert changed and payload == original and projected["snapshot_state"] == "stale"
    assert (
        projected["options"] == payload["options"]
        and projected["joint_analysis"] == payload["joint_analysis"]
    )
    payload["data_quality"]["option_currency"] = {"version": CURRENCY_VERSION, "status": "verified"}
    current, changed = project_cached_option_currency(payload)
    assert not changed and current is payload


@pytest.mark.asyncio
async def test_get_legacy_metadata_tracks_refresh_without_network_or_store_write(monkeypatch):
    from app.services.btc_derivatives import live_service

    payload = {
        "generated_at": NOW.isoformat(),
        "snapshot_state": "live",
        "data_quality": {"primary_option_provider": "bybit"},
        "options": {"metrics": {"retained": 123}},
    }
    original = deepcopy(payload)

    @asynccontextmanager
    async def session():
        yield object()

    repository = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=payload))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repository)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "fresh")
    for name in ("oi", "funding", "history", "quote", "basis", "clock", "skew", "iv", "protection"):
        monkeypatch.setattr(live_service, f"project_cached_{name}", lambda value: (value, False))
    collector = SimpleNamespace(
        snapshot=AsyncMock(side_effect=AssertionError("GET fetched source"))
    )
    reader = live_service.BtcDerivativesLiveService(collector=collector)
    reader.enqueue_refresh = Mock()
    result = await reader.dashboard()
    assert result.cache_state == "stale" and result.options.metrics["retained"] == 123
    assert result.data_quality.option_currency["status"] == "unverified" and original == payload
    collector.snapshot.assert_not_awaited()
    reader.enqueue_refresh.assert_called_once()
