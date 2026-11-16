"""Explicit current metadata, not an assumed eight-hour or historical interval."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from test_btc_source_backoff import network

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.funding_contract import comparable_funding
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.funding_inputs import attach_binance_funding
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.normalizer import normalize_binance_perp
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime(2026, 10, 30, 1, tzinfo=timezone.utc)
TS = int(NOW.timestamp() * 1000)


def premium(**changes):
    return {
        "symbol": "BTCUSDT",
        "markPrice": "80000",
        "indexPrice": "79999",
        "lastFundingRate": "0.0001",
        "time": TS,
        "nextFundingTime": TS + 3600000,
        **changes,
    }


def target(wire=None):
    return normalize_binance_perp(
        wire or premium(),
        open_interest={"symbol": "BTCUSDT", "openInterest": "100", "time": TS},
        ticker={},
        collected_at=NOW,
    )


@pytest.mark.parametrize("hours", [1, 4, 8])
def test_explicit_current_period_and_zero_rate_survive_without_scaling(hours):
    raw = premium(lastFundingRate="0")
    row = target(raw)
    info = [{"symbol": "BTCUSDT", "fundingIntervalHours": hours}]
    before = deepcopy((raw, info))
    attach_binance_funding(row, raw, info, NOW + timedelta(seconds=7))
    assert row.funding_rate == 0 and row.funding_period_minutes == hours * 60
    assert (
        row.funding_rate_kind == "current_period"
        and row.funding_settlement_at == NOW + timedelta(hours=1)
    )
    assert comparable_funding(row) == (hours == 8)
    assert row.field_timestamps["funding_rate"] == NOW
    assert row.field_timestamps["funding_period_minutes"] == NOW + timedelta(seconds=7)
    assert "receipt UTC" in row.field_sources["funding_period_minutes"]
    assert (raw, info) == before


@pytest.mark.parametrize(
    "info",
    [
        None,
        {},
        [],
        [{"symbol": "ETHUSDT", "fundingIntervalHours": 8}],
        [{"symbol": "BTCUSDT"}],
        [{"symbol": "BTCUSDT", "fundingIntervalHours": True}],
        [{"symbol": "BTCUSDT", "fundingIntervalHours": "NaN"}],
        [{"symbol": "BTCUSDT", "fundingIntervalHours": "0.5"}],
        [
            {"symbol": "BTCUSDT", "fundingIntervalHours": 8},
            {"symbol": "BTCUSDT", "fundingIntervalHours": 4},
        ],
    ],
)
def test_missing_or_conflicting_metadata_does_not_invent_default(info):
    row = target()
    attach_binance_funding(row, premium(), info, NOW)
    assert row.funding_rate == 0.0001 and row.mark_price == 80000
    assert row.native_open_interest == 100 and row.funding_period_minutes is None
    assert row.funding_rate_kind == "unknown" and not comparable_funding(row)
    assert row.funding_settlement_at == NOW + timedelta(hours=1)


@pytest.mark.parametrize(
    "receipt",
    [
        None,
        NOW.replace(tzinfo=None),
        NOW - timedelta(seconds=61),
        NOW + timedelta(seconds=61),
        "bad",
    ],
)
def test_original_metadata_receipt_must_be_coherent_and_aware(receipt):
    row = target()
    attach_binance_funding(
        row, premium(), [{"symbol": "BTCUSDT", "fundingIntervalHours": 8}], receipt
    )
    assert row.funding_period_minutes is None and row.funding_rate == 0.0001


@pytest.mark.parametrize(
    "changes",
    [
        {"symbol": "ETHUSDT"},
        {"symbol": None},
        {"time": None},
        {"nextFundingTime": None},
        {"nextFundingTime": TS - 31000},
        {"nextFundingTime": TS + 8 * 3600000 + 31000},
        {"lastFundingRate": "NaN"},
    ],
)
def test_wrong_product_clock_or_settlement_cannot_validate_period(changes):
    raw = premium(**changes)
    row = target(raw)
    attach_binance_funding(row, raw, [{"symbol": "BTCUSDT", "fundingIntervalHours": 8}], NOW)
    assert row.funding_period_minutes is None and not comparable_funding(row)


def test_identical_metadata_repeats_are_idempotent_but_history_never_infers_period():
    row = target()
    info = [{"symbol": "BTCUSDT", "fundingIntervalHours": 8}] * 2
    attach_binance_funding(row, premium(), info, NOW)
    assert comparable_funding(row)
    result = AdapterResult(provider="binance_futures")
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY["binance_futures"], None, None)
    adapter._normalize(
        {
            "premium_index": premium(),
            "funding_history": [
                {"symbol": "BTCUSDT", "fundingTime": TS - n * 8 * 3600000, "fundingRate": "0.0001"}
                for n in range(10)
            ],
        },
        result,
        received_at={"premium_index": NOW, "funding_history": NOW},
    )
    assert result.perps[0].funding_period_minutes is None


def test_adapter_read_model_comparison_uses_only_verified_eight_hour_inputs():
    for hours, expected in [(8, 1), (4, 0)]:
        result = AdapterResult(provider="binance_futures")
        adapter = PublicProviderAdapter(PROVIDER_REGISTRY["binance_futures"], None, None)
        adapter._normalize(
            {
                "premium_index": premium(),
                "funding_info": [{"symbol": "BTCUSDT", "fundingIntervalHours": hours}],
            },
            result,
            received_at={"premium_index": NOW, "funding_info": NOW},
        )
        source = LiveSnapshotEnvelope(snapshot_state="live", data_timestamp=NOW, perps=result.perps)
        view = _empty_dashboard(
            source, expiry_mode="fixed", maturity_bucket="60D", window=None, strike_range_pct="30"
        )
        assert view.futures.rows[0].funding_period_minutes == hours * 60
        assert view.futures.metrics["funding_comparison"]["included_contracts"] == expected
        assert (view.futures.metrics["funding_median"] is None) == (expected == 0)


@pytest.mark.asyncio
async def test_http_success_with_omitted_interval_is_partial_but_preserves_other_readings(
    tmp_path, monkeypatch
):
    bodies = {
        "premiumIndex": premium(),
        "fundingInfo": [],
        "openInterest": {"symbol": "BTCUSDT", "openInterest": "100", "time": TS},
        "24hr": {"symbol": "BTCUSDT", "quoteVolume": "100000"},
    }
    # This test crosses the HTTP/cache receipt boundary, so its source packets
    # use a current clock. Pure parser fixtures above use an explicit NOW.
    current_ts = int(datetime.now(timezone.utc).timestamp() * 1000)
    bodies["premiumIndex"].update(time=current_ts, nextFundingTime=current_ts + 3600000)
    bodies["openInterest"]["time"] = current_ts
    bodies["24hr"]["closeTime"] = current_ts
    calls = network(
        monkeypatch, lambda r: httpx.Response(200, json=bodies[r.url.path.rsplit("/", 1)[-1]])
    )
    cache, http = LiveSourceCache(tmp_path / "cache"), SourceHttpClient()
    spec = PROVIDER_REGISTRY["binance_futures"]
    spec = replace(spec, endpoints=tuple(e for e in spec.endpoints if e.capability == "perps"))
    result = await PublicProviderAdapter(spec, http, cache).collect(force=True)
    assert len(calls) == result.endpoint_success == result.endpoint_total == 4
    assert not result.errors
    assert set(result.missing_fields) == {
        "BTCUSDT.funding_period_minutes",
        "BTCUSDT.funding_rate_kind",
    }
    assert result.perps[0].mark_price == 80000 and result.perps[0].funding_rate == 0.0001
    status = next(
        s
        for s in LiveCollector(cache=cache, http=http).statuses([result])
        if s.provider == spec.key
    )
    assert status.status == "partial" and status.missing_fields == result.missing_fields
