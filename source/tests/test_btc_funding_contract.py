"""Funding is comparable only when its native period and interpretation match."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services.btc_derivatives.cached_funding_projection import project_cached_funding
from app.services.btc_derivatives.funding_contract import (
    comparable_funding,
    funding_metrics,
    funding_signal,
    interval_minutes,
    native_rate,
    verified_funding,
)
from app.services.btc_derivatives.futures_read_model import (
    current_futures_rows,
    futures_read_rows,
    futures_snapshots,
)
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.funding_inputs import (
    attach_bitget_funding,
    attach_okx_funding,
)
from app.services.btc_derivatives.sources.normalizer import (
    normalize_deribit_future,
    normalize_simple_perp,
)
from app.services.btc_derivatives.sources.perpetual_retention import retain_perpetuals
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime(2026, 10, 29, 7, tzinfo=timezone.utc)
TS = int(NOW.timestamp() * 1000)


def row(rate=0.0001, **kwargs):
    return dict(
        exchange="okx",
        instrument="BTC-USDT-SWAP",
        funding_rate=rate,
        expiry=None,
        **(verified_funding(480, "current_period") | kwargs),
    )


@pytest.mark.parametrize(
    "value", [None, True, False, "NaN", "Infinity", "-1", "0", "1e9999999", "0.001"]
)
def test_invalid_intervals_cannot_invent_eight_hours(value):
    assert interval_minutes(value) is None


def test_native_periods_are_exact_in_minutes():
    assert interval_minutes("8") == 480
    assert interval_minutes("1") == 60
    assert interval_minutes("0.5") == 30
    assert interval_minutes("6") == 360


def test_comparison_keeps_current_eight_hour_contracts_and_real_zero():
    rows = [
        row(0),
        row(-0.0002),
        row(1, funding_period_minutes=60),
        row(1, funding_rate_kind="accumulated"),
        row(1, funding_rate_kind="next_period"),
        row(1, funding_contract_version=None),
        row(1, retained_fields={"funding_rate": NOW}),
    ]
    original = deepcopy(rows)
    result = funding_metrics(rows)
    assert result["average_funding_rate"] == result["funding_median"] == -0.0001
    assert result["funding_comparison"]["included_contracts"] == 2
    assert result["funding_comparison"]["status"] == "partial"
    assert rows == original


@pytest.mark.parametrize("rate", [None, True, "NaN", "Infinity", "not-a-rate"])
def test_invalid_native_rates_are_not_zero_or_comparable(rate):
    assert native_rate(rate) is None
    assert not comparable_funding(row(rate))


def test_unsupported_cohort_is_unknown_not_neutral_and_thresholds_are_unchanged():
    assert (
        funding_signal(funding_metrics([row(0.01, funding_period_minutes=60)]))
        == "data_insufficient"
    )
    for value, state in [(0, "neutral"), (0.0003, "positive_hot"), (-0.0003, "negative_hot")]:
        assert funding_signal(funding_metrics([row(value)])) == state


def test_okx_schedule_and_collection_mechanism_are_not_guessed():
    target = normalize_simple_perp("okx", "BTC-USDT-SWAP", funding_rate=0.0001)
    wire = dict(
        fundingTime=str(TS + 3600000),
        nextFundingTime=str(TS + 32400000),
        ts=str(TS),
        method="current_period",
    )
    attach_okx_funding(target, wire, "funding_usdt")
    assert target.funding_period_minutes == 480 and target.funding_rate_kind == "current_period"
    assert comparable_funding(target)
    wire["method"] = "next_period"
    attach_okx_funding(target, wire, "funding_usdt")
    assert not comparable_funding(target) and target.funding_rate == 0.0001
    wire.pop("nextFundingTime")
    attach_okx_funding(target, wire, "funding_usdt")
    assert target.funding_period_minutes is None


def test_bitget_ticker_rate_needs_coherent_matching_period_metadata():
    target = normalize_simple_perp("bitget", "BTCUSDT", funding_rate=0.0001)
    target.field_sources["funding_rate"] = "ticker.fundingRate"
    ticker = {"ts": str(TS)}
    funding = {"fundingRate": "0.0001", "fundingRateInterval": "8", "nextUpdate": str(TS + 3600000)}
    attach_bitget_funding(target, ticker, funding, NOW)
    assert comparable_funding(target)
    attach_bitget_funding(target, ticker, funding, NOW - timedelta(seconds=61))
    assert target.funding_rate == 0.0001 and target.funding_period_minutes is None


def test_impossible_next_settlement_does_not_validate_a_current_period():
    target = normalize_simple_perp("okx", "BTC-USDT-SWAP", funding_rate=0.0001)
    attach_okx_funding(
        target,
        dict(
            fundingTime=str(TS + 20 * 3600000),
            nextFundingTime=str(TS + 28 * 3600000),
            ts=str(TS),
            method="current_period",
        ),
        "funding_usdt",
    )
    assert target.funding_period_minutes is None and not comparable_funding(target)


def test_funding_restore_keeps_the_rate_and_period_as_one_observation():
    prior = normalize_simple_perp(
        "bybit",
        "BTCUSDT",
        funding_rate=0.001,
        collected_at=NOW,
        **verified_funding(480, "current_period"),
    )
    new = normalize_simple_perp(
        "bybit",
        "BTCUSDT",
        funding_rate=None,
        collected_at=NOW + timedelta(minutes=1),
        **verified_funding(240, "current_period"),
    )
    restored = retain_perpetuals([new], [prior], as_of=new.collected_at, max_age_seconds=7200)[0]
    assert restored.funding_rate == 0.001 and restored.funding_period_minutes == 480
    assert not comparable_funding(restored)
    new.funding_rate = 0
    new.funding_period_minutes = None
    current = retain_perpetuals([new], [prior], as_of=new.collected_at, max_age_seconds=7200)[0]
    assert current.funding_rate == 0 and current.funding_period_minutes is None


def test_deribit_and_hyperliquid_keep_their_native_meaning_without_scaling():
    deribit = normalize_deribit_future(
        {"instrument_name": "BTC-PERPETUAL", "funding_8h": 0.002, "current_funding": 0}
    )
    assert deribit.funding_rate == 0.002 and deribit.funding_rate_kind == "accumulated"
    assert deribit.funding_period_minutes == 480 and not comparable_funding(deribit)
    result = AdapterResult(provider="hyperliquid")
    PublicProviderAdapter(PROVIDER_REGISTRY["hyperliquid"], None, None)._normalize(
        {"meta_and_contexts": [{"universe": [{"name": "BTC"}]}, [{"funding": "0.0000125"}]]},
        result,
        received_at={"meta_and_contexts": NOW},
    )
    hourly = result.perps[0]
    assert hourly.funding_rate == 0.0000125 and hourly.funding_period_minutes == 60
    assert not comparable_funding(hourly)


def test_bybit_period_and_native_server_clock_come_from_its_own_ticker():
    result = AdapterResult(provider="bybit")
    PublicProviderAdapter(PROVIDER_REGISTRY["bybit"], None, None)._normalize(
        {
            "linear_tickers": {
                "retCode": 0,
                "time": TS,
                "result": {
                    "category": "linear",
                    "list": [{"symbol": "BTCUSDT", "fundingRate": "0", "fundingIntervalHour": "8"}],
                },
            }
        },
        result,
    )
    assert result.perps[0].funding_period_minutes == 480
    assert result.perps[0].field_timestamps["funding_rate"] == NOW
    assert comparable_funding(result.perps[0])


def test_contract_metadata_survives_display_while_unmatched_chart_rates_are_excluded():
    source = normalize_simple_perp(
        "hyperliquid", "BTC-PERP", funding_rate=0.01, **verified_funding(60, "current_period")
    )
    rows, _ = futures_read_rows(futures_snapshots([source]), as_of=NOW.date())
    assert rows[0]["funding_rate"] == 0.01 and rows[0]["funding_period_minutes"] == 60
    assert current_futures_rows(rows)[0]["funding_rate"] is None


def test_legacy_projection_drops_only_unverified_funding_not_independent_axes():
    from test_btc_futures_oi_contract import legacy_payload

    payload = legacy_payload()
    payload["futures"]["metrics"].update(funding_median=1, average_funding_rate=1)
    original = deepcopy(payload)
    result, changed = project_cached_funding(payload)
    assert changed and payload == original
    assert result["futures"]["rows"] == payload["futures"]["rows"]
    assert result["futures"]["metrics"]["funding_median"] is None
    signals = result["joint_analysis"]["evidence_groups"]["futures"]["signals"]
    assert "price_up_oi_up" in signals and "positive_hot" not in signals
    assert result["options"] == payload["options"]
    assert result["data_timestamp"] == payload["data_timestamp"]
    assert project_cached_funding(result)[1] is False


@pytest.mark.asyncio
async def test_legacy_published_context_is_projected_without_collection_write_or_enqueue(
    monkeypatch,
):
    from test_btc_futures_oi_contract import legacy_payload

    from app.services.btc_derivatives import live_service

    payload = legacy_payload()
    payload["futures"]["metrics"]["oi_contract_version"] = "futures-oi.v2"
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
    service = live_service.BtcDerivativesLiveService(
        collector=SimpleNamespace(snapshot=AsyncMock())
    )
    service.enqueue_refresh = Mock(side_effect=AssertionError("context must not enqueue"))
    result = await service.read_published_dashboard()
    assert result.cache_state == "stale" and result.futures.metrics["funding_median"] is None
    assert result.futures.rows[0].funding_rate == 0.0001
    assert payload == original
    service.collector.snapshot.assert_not_awaited()


def test_public_api_preserves_native_rate_period_and_comparison_contract(monkeypatch):
    from test_btc_derivatives_api import _client

    from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
    from app.services.btc_derivatives import live_service

    source = normalize_simple_perp(
        "bybit",
        "BTCUSDT",
        mark_price="100",
        index_price="100.1",
        open_interest_usd="1000",
        funding_rate=0.0001,
        **verified_funding(480, "current_period"),
    )
    envelope = LiveSnapshotEnvelope(snapshot_state="live", data_timestamp=NOW, perps=[source])
    dashboard = live_service._empty_dashboard(
        envelope,
        expiry_mode="constant_maturity",
        maturity_bucket="60D",
        window=None,
        strike_range_pct="30",
    )
    monkeypatch.setattr(
        live_service.btc_derivatives_live_service, "dashboard", AsyncMock(return_value=dashboard)
    )
    response = _client().get("/api/v1/btc-derivatives/dashboard")
    assert response.status_code == 200
    body = response.json()
    assert body["futures"]["rows"][0]["funding_rate"] == 0.0001
    assert body["futures"]["rows"][0]["funding_period_minutes"] == 480
    assert body["futures"]["metrics"]["funding_comparison"]["included_contracts"] == 1
