"""Observation time does not advance when cached facts are reassembled."""

import json
import sqlite3
from contextlib import asynccontextmanager, closing
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.schemas.btc_derivatives import BtcDerivativesDashboardResponse
from app.schemas.btc_derivatives_sources import (
    LiveSnapshotEnvelope,
    NormalizedOptionQuote,
    NormalizedPerpSnapshot,
)
from app.services.btc_derivatives.archive import DerivativesArchive
from app.services.btc_derivatives.cached_clock_projection import (
    LEGACY_CLOCK_REASON,
    project_cached_clock,
    quarantine_snapshot_clock,
)
from app.services.btc_derivatives.snapshot_clock import (
    SNAPSHOT_CLOCK_VERSION,
    chart_clock,
    clock,
    snapshot_clock,
)
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.normalizer import normalize_okx_options
from app.services.btc_derivatives.sources.option_clock import bind_option_clocks
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def option(**extra):
    return NormalizedOptionQuote(
        **{
            "provider": "deribit",
            "instrument": "BTC-27NOV26-80000-C",
            "expiry": "2026-11-27",
            "strike": 80000,
            "option_type": "call",
            "mark_price": 100,
            "open_interest": 10,
            "underlying_price": 80000,
            "iv": 0.4,
            "collected_at": NOW - timedelta(seconds=12),
            "provider_timestamp": NOW - timedelta(seconds=20),
            **extra,
        }
    )


def perp(**extra):
    at = NOW - timedelta(seconds=10)
    return NormalizedPerpSnapshot(
        **{
            "provider": "deribit",
            "instrument": "BTC-PERPETUAL",
            "mark_price": "80000",
            "native_open_interest": "1000",
            "native_oi_unit": "USD",
            "open_interest_usd": "1000",
            "quote_currency": "USD",
            "oi_currency": "USD",
            "input_contract_version": "deribit-btc-inverse.v1",
            "normalization_version": "futures-oi.v2",
            "collected_at": at,
            "provider_timestamp": at,
            "field_timestamps": {
                "mark_price": at,
                "native_open_interest": at,
                "open_interest_usd": at,
            },
            **extra,
        }
    )


def test_clock_uses_only_real_values_and_never_collected_or_generation_time():
    assert snapshot_clock(options=[option()], perps=[perp()], as_of=NOW) == NOW - timedelta(
        seconds=10
    )
    unknown = option(provider_timestamp=None, collected_at=NOW)
    assert snapshot_clock(options=[unknown], as_of=NOW) is None
    placeholder = perp(mark_price=None, native_open_interest=None, open_interest_usd=None)
    assert snapshot_clock(perps=[placeholder], as_of=NOW) is None
    assert clock("2026-10-30") is clock("2026-10-30T01:00:00") is None
    assert clock("2026-10-30T09:00:00+08:00").isoformat() == "2026-10-30T01:00:00+00:00"


def test_option_receipt_is_original_without_relabeling_it_as_a_provider_tick():
    row = option(provider="bybit", provider_timestamp=None, collected_at=NOW)
    received = NOW - timedelta(seconds=12)
    bind_option_clocks("bybit", [row], {}, {"option_tickers": received})
    assert row.provider_timestamp is None and row.collected_at == row.observed_at == received
    assert row.observation_clock_basis == "received"
    bind_option_clocks("bybit", [row], {}, {"option_tickers": received})
    assert row.observed_at == received


@pytest.mark.asyncio
async def test_clockless_option_raw_cache_preserves_original_receipt_across_normalization(tmp_path):
    cache = LiveSourceCache(tmp_path)
    from app.services.btc_derivatives.sources.bybit_catalog import fetch_catalog

    # Isolate quote-clock reuse from recovery of an unproven legacy catalogue.
    catalog, _ = await fetch_catalog(
        SimpleNamespace(
            request=AsyncMock(
                return_value=(
                    {
                        "retCode": 0,
                        "result": {"category": "option", "list": [], "nextPageCursor": ""},
                    },
                    0,
                    200,
                )
            )
        ),
        PROVIDER_REGISTRY["bybit"],
        next(e for e in PROVIDER_REGISTRY["bybit"].endpoints if e.name == "option_instruments"),
        force=True,
    )
    cache.write_raw("bybit", "option_instruments", catalog)
    received = cache.write_raw(
        "bybit",
        "option_tickers",
        {
            "retCode": 0,
            "result": {
                "list": [
                    {
                        "symbol": "BTC-27NOV26-80000-C",
                        "markPrice": "1000",
                        "underlyingPrice": "80000",
                        "markIv": "0.4",
                        "openInterest": "10",
                    }
                ]
            },
        },
    )
    http = SimpleNamespace(
        request=AsyncMock(side_effect=AssertionError("cached read must not fetch"))
    )
    spec = replace(
        PROVIDER_REGISTRY["bybit"],
        endpoints=tuple(
            e
            for e in PROVIDER_REGISTRY["bybit"].endpoints
            if e.name in {"option_instruments", "option_tickers"}
        ),
    )
    adapter = PublicProviderAdapter(spec, http, cache)
    first, second = await adapter.collect(), await adapter.collect()
    assert first.options[0].provider_timestamp is None
    assert first.options[0].collected_at == second.options[0].collected_at == received
    assert first.options[0].observed_at == second.options[0].observed_at == received
    http.request.assert_not_awaited()


def test_invalid_option_native_time_is_not_published_as_a_future_observation():
    row = option(provider_timestamp=NOW + timedelta(hours=1))
    bind_option_clocks("deribit", [row], {}, {"option_book": NOW})
    assert row.provider_timestamp is None and row.observed_at == NOW
    assert row.observation_clock_basis == "received"


def okx_option_inputs(summary=True):
    ticker_at = NOW - timedelta(seconds=20)
    summary_at = NOW - timedelta(seconds=10)
    symbol = "BTC-USD-261127-80000-C"
    ticker = {
        "instId": symbol,
        "idxPx": "80000",
        "bidPx": "0.01",
        "askPx": "0.02",
        "markPx": "0.015",
        "oi": "10",
        "markVol": "0.4",
        "ts": str(int(ticker_at.timestamp() * 1000)),
    }
    details = {
        "instId": symbol,
        "ts": str(int(summary_at.timestamp() * 1000)),
        **({"markVol": "0.5", "deltaBS": "0.5"} if summary else {}),
    }
    raw = {"option_tickers": {"data": [ticker]}, "option_summary": {"data": [details]}}
    rows = normalize_okx_options([], [ticker], [details])
    receipts = {
        "option_tickers": ticker_at + timedelta(seconds=2),
        "option_summary": summary_at + timedelta(seconds=2),
        "option_instruments": NOW,
    }
    return raw, rows, receipts


@pytest.mark.parametrize("used", [True, False])
def test_only_contributing_summary_input_can_advance_option_clock(used):
    raw, rows, receipts = okx_option_inputs(used)
    values = rows[0].model_dump(
        exclude={
            "collected_at",
            "observed_at",
            "observation_clock_basis",
            "native_quote_at",
            "valuation_at",
        }
    )
    bind_option_clocks("okx", rows, raw, receipts)
    assert rows[0].observed_at == NOW - timedelta(seconds=10 if used else 20)
    assert rows[0].collected_at == receipts["option_summary" if used else "option_tickers"]
    assert (
        rows[0].model_dump(
            exclude={
                "collected_at",
                "observed_at",
                "observation_clock_basis",
                "native_quote_at",
                "valuation_at",
            }
        )
        == values
    )


def test_chart_clocks_are_scoped_and_old_basis_does_not_become_new_with_mark():
    row = perp(
        mark_price="90000",
        basis_pct=0.005,
        retained_fields={"basis_pct": NOW - timedelta(minutes=5)},
        field_timestamps={"mark_price": NOW, "basis_pct": NOW - timedelta(minutes=5)},
    )
    assert chart_clock("term_structure", {}, perps=[row], as_of=NOW) is None
    assert chart_clock(
        "strike_surface", {}, options=[option()], perps=[row], as_of=NOW
    ) == NOW - timedelta(seconds=20)
    old = NOW - timedelta(days=1)
    assert (
        chart_clock(
            "options_risk_premium_history",
            {},
            options=[option()],
            history=[{"timestamp": old.isoformat()}],
            as_of=NOW,
        )
        == old
    )
    assert (
        chart_clock(
            "key_levels_history", {}, history=[{"timestamp": old.date().isoformat()}], as_of=NOW
        )
        is None
    )


@pytest.mark.asyncio
async def test_cached_collection_keeps_same_observation_and_deduplicates_archive(
    tmp_path, monkeypatch
):
    from app.services.btc_derivatives.sources import collector as module

    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    current = [NOW]

    class WallClock(datetime):
        @classmethod
        def now(cls, zone=None):
            return current[0]

    monkeypatch.setattr(module, "datetime", WallClock)
    quote = option(observed_at=NOW - timedelta(seconds=20), observation_clock_basis="source")
    result = AdapterResult(
        provider="deribit", options=[quote], perps=[perp()], endpoint_success=4, endpoint_total=4
    )
    cache = LiveSourceCache(tmp_path / "cache")
    archive = DerivativesArchive(tmp_path / "archive")
    collector = LiveCollector(cache=cache, archive=archive)
    collector.adapters = {"deribit": SimpleNamespace(collect=AsyncMock(return_value=result))}
    first = await collector.collect()
    current[0] += timedelta(seconds=20)
    second = await collector.collect()
    assert first.data_timestamp == second.data_timestamp == NOW - timedelta(seconds=10)
    assert first.data_clock_version == second.data_clock_version == SNAPSHOT_CLOCK_VERSION
    assert second.options[0].collected_at == quote.collected_at
    with closing(sqlite3.connect(archive.index_path)) as db:
        assert db.execute("SELECT COUNT(*) FROM partitions").fetchone()[0] == 2


@pytest.mark.asyncio
async def test_clockless_readout_is_readable_but_does_not_publish_new_observations(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    archive = DerivativesArchive(tmp_path / "archive")
    cache = LiveSourceCache(tmp_path / "cache")
    collector = LiveCollector(cache=cache, archive=archive)
    result = AdapterResult(
        provider="deribit",
        options=[option(provider_timestamp=None)],
        endpoint_success=4,
        endpoint_total=4,
    )
    collector.adapters = {"deribit": SimpleNamespace(collect=AsyncMock(return_value=result))}
    view = await collector.collect()
    assert view.options[0].mark_price == 100 and view.snapshot_state == "stale"
    assert view.data_timestamp is None and not cache.snapshot_path.exists()
    with closing(sqlite3.connect(archive.index_path)) as db:
        assert db.execute("SELECT COUNT(*) FROM partitions").fetchone()[0] == 0


@pytest.mark.parametrize("clocked", [True, False])
def test_cache_age_is_separate_from_hourly_observation_age(tmp_path, clocked):
    cache = LiveSourceCache(tmp_path)
    observed = NOW - timedelta(minutes=50) if clocked else None
    payload = {
        "data_timestamp": observed.isoformat() if observed else None,
        "data_clock_version": SNAPSHOT_CLOCK_VERSION,
        "snapshot_state": "live" if clocked else "stale",
    }
    original = deepcopy(payload)
    cache.write_snapshot(payload)
    assert payload == original and cache.read_snapshot(30) == payload
    data = json.loads(cache.snapshot_path.read_text())
    assert "_cached_at" in data
    data["_cached_at"] = (NOW - timedelta(seconds=40)).isoformat()
    cache.snapshot_path.write_text(json.dumps(data))
    assert cache.read_snapshot(30) is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("_cached_at", "2026-10-30"),
        ("_cached_at", "bad"),
        ("_cached_at", "future_clock"),
        ("data_timestamp", "bad"),
        ("data_timestamp", "2026-10-30"),
        pytest.param("data_timestamp", (NOW - timedelta(hours=3)).isoformat(), id="overage-clock"),
    ],
)
def test_bad_or_overage_cache_clocks_do_not_gain_a_fresh_read(tmp_path, field, value):
    if value == "future_clock":
        value = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    cache = LiveSourceCache(tmp_path)
    cache.write_snapshot({"data_timestamp": NOW.isoformat()})
    data = json.loads(cache.snapshot_path.read_text())
    data[field] = value
    cache.snapshot_path.write_text(json.dumps(data))
    assert cache.read_snapshot(7200) is None


def test_legacy_normalized_clock_projection_uses_source_time_and_preserves_input():
    row = perp()
    envelope = LiveSnapshotEnvelope(snapshot_state="live", data_timestamp=NOW, perps=[row])
    original = row.model_dump(mode="json")
    quarantine_snapshot_clock(envelope)
    assert envelope.data_timestamp == NOW - timedelta(seconds=10)
    assert envelope.snapshot_state == "stale" and LEGACY_CLOCK_REASON in envelope.missing_reasons
    assert row.model_dump(mode="json") == original


def test_published_unknown_time_preserves_readouts_and_never_uses_generated_at():
    payload = {
        "generated_at": NOW.isoformat(),
        "data_timestamp": NOW.isoformat(),
        "snapshot_state": "live",
        "futures": {"rows": []},
        "options": {
            "chain": [{"strike": 80000}],
            "charts": {"strike_surface": {"metadata": {"updated_at": NOW.isoformat()}}},
        },
    }
    before = deepcopy(payload)
    view, changed = project_cached_clock(payload)
    assert changed and payload == before
    assert (
        view["data_timestamp"] is None and view["options"]["chain"] == payload["options"]["chain"]
    )
    assert view["options"]["charts"]["strike_surface"]["metadata"]["updated_at"] is None
    assert project_cached_clock(view) == (view, False)


def test_published_known_window_owns_its_time_even_when_other_quotes_have_no_clock():
    at = NOW - timedelta(minutes=50)
    payload = {
        "generated_at": NOW.isoformat(),
        "data_timestamp": NOW.isoformat(),
        "futures": {"rows": [], "price_oi": {"end_at": at.isoformat()}},
    }
    view, _ = project_cached_clock(payload)
    assert view["data_timestamp"] == at.isoformat()


@pytest.mark.parametrize("bad", ["bad", "2026-10-30T00:00:00", "future_clock"])
def test_version_marker_does_not_make_a_bad_clock_trustworthy(bad):
    if bad == "future_clock":
        bad = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    row = perp().model_dump(mode="json")
    row.update(exchange="deribit", timestamp=NOW.isoformat())
    payload = {
        "snapshot_state": "live",
        "data_clock_version": SNAPSHOT_CLOCK_VERSION,
        "data_timestamp": bad,
        "futures": {"rows": [row]},
    }
    view, changed = project_cached_clock(payload)
    assert changed and view["snapshot_state"] == "stale"
    assert clock(view["data_timestamp"]) == NOW - timedelta(seconds=10)


@pytest.mark.asyncio
@pytest.mark.parametrize("observed", [NOW - timedelta(minutes=5), None])
async def test_publication_metadata_does_not_replace_data_time_with_publication_time(
    monkeypatch, observed
):
    from app.services.btc_derivatives import live_service

    @asynccontextmanager
    async def writer():
        yield object()

    repo = SimpleNamespace(upsert_page_snapshot_cache=AsyncMock())
    monkeypatch.setattr(live_service.db_manager, "writer_session", writer)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repo)
    dashboard = BtcDerivativesDashboardResponse(
        generated_at=NOW.isoformat(),
        data_timestamp=observed.isoformat() if observed else None,
        snapshot_state="live" if observed else "stale",
        data_clock_version=SNAPSHOT_CLOCK_VERSION,
    )
    service = live_service.BtcDerivativesLiveService(collector=object())
    await service._publish_dashboard(dashboard, "clock-test", reason="verification")
    values = repo.upsert_page_snapshot_cache.await_args.kwargs
    assert values["data_ts"] == values["source_updated_at"] == observed
    assert values["snapshot_at"] >= NOW
    assert values["cache_state"] == ("fresh" if observed else "stale")


@pytest.mark.asyncio
async def test_unknown_data_clock_never_generates_daily_metrics_at_wall_time():
    from unittest.mock import Mock

    from app.services.btc_derivatives.live_service import BtcDerivativesLiveService

    envelope = LiveSnapshotEnvelope(
        snapshot_state="stale",
        options=[option(provider_timestamp=None)],
        data_clock_version=SNAPSHOT_CLOCK_VERSION,
    )
    collector = SimpleNamespace(
        snapshot=AsyncMock(return_value=envelope),
        archive=SimpleNamespace(read_records=Mock(return_value=[]), append=Mock()),
        cache=SimpleNamespace(read_history=Mock(return_value=[]), append_daily=Mock()),
    )
    dashboard = BtcDerivativesDashboardResponse(
        generated_at=NOW.isoformat(),
        snapshot_state="stale",
        data_clock_version=SNAPSHOT_CLOCK_VERSION,
        options={"metrics": {"constant_maturity_protection_cost": {"status": "unavailable"}}},
    )
    builder = SimpleNamespace(build_dashboard=Mock(return_value=dashboard))
    service = BtcDerivativesLiveService(collector=collector, dashboard_builder=builder)
    result = await service.dashboard(force=True)
    assert result is dashboard and result.data_timestamp is None
    collector.cache.append_daily.assert_not_called()
    collector.archive.append.assert_not_called()


@pytest.mark.asyncio
async def test_legacy_published_clock_recovery_keeps_prices_without_get_fetch_or_rewrite(
    monkeypatch,
):
    from unittest.mock import Mock

    from app.services.btc_derivatives import live_service

    payload = {
        "generated_at": NOW.isoformat(),
        "snapshot_state": "live",
        "data_timestamp": NOW.isoformat(),
        "futures": {
            "metrics": {
                "oi_contract_version": "futures-oi.v2",
                "funding_contract_version": "funding-period.v1",
            },
            "rows": [
                {
                    "exchange": "deribit",
                    "instrument": "BTC-PERPETUAL",
                    "timestamp": NOW.isoformat(),
                    "input_contract_version": "deribit-btc-inverse.v1",
                    "quote_currency": "USD",
                    "oi_currency": "USD",
                    "normalization_version": "futures-oi.v2",
                    "mark_price": "80000",
                    "open_interest_usd": "1000",
                }
            ],
        },
    }
    original = deepcopy(payload)

    @asynccontextmanager
    async def session():
        yield object()

    repo = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=payload))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repo)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "fresh")
    collector = SimpleNamespace(
        snapshot=AsyncMock(side_effect=AssertionError("GET must not fetch"))
    )
    service = live_service.BtcDerivativesLiveService(collector=collector)
    service.enqueue_refresh = Mock()
    view = await service.dashboard()
    assert view.data_timestamp is None and view.cache_state == "stale"
    assert view.futures.rows[0].mark_price == 80000
    assert view.data_clock_version == SNAPSHOT_CLOCK_VERSION and payload == original
    collector.snapshot.assert_not_awaited()
    service.enqueue_refresh.assert_called_once()
