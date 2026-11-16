"""OI unit, precision, cohort and immutable-cache recovery regressions."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app.schemas.btc_derivatives import FuturesRow
from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_oi_projection import (
    LEGACY_OI_REASON,
    project_cached_oi,
    quarantine_snapshot_oi,
)
from app.services.btc_derivatives.futures_metrics import (
    aggregate_oi_change_pct,
    futures_metrics,
    unique_futures,
)
from app.services.btc_derivatives.futures_oi import FUTURES_OI_VERSION, amount, product, total
from app.services.btc_derivatives.live_service import BtcDerivativesLiveService
from app.services.btc_derivatives.market_state_engine import build_market_state
from app.services.btc_derivatives.models import FuturesSnapshot
from app.services.btc_derivatives.sources.adapters import PublicProviderAdapter
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.http import SourceHttpClient
from app.services.btc_derivatives.sources.normalizer import (
    normalize_binance_perp,
    normalize_deribit_future,
    normalize_deribit_option,
    normalize_simple_perp,
)
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime(2026, 10, 24, 2, 40, 1, tzinfo=timezone.utc)


def inverse(**overrides):
    return {
        "instrument_name": "BTC-27NOV26",
        "base_currency": "BTC",
        "quote_currency": "USD",
        "open_interest": "37023330",
        "mark_price": "81281.87",
        "creation_timestamp": 1792809600870,
        **overrides,
    }


def row(instrument="BTC-PERPETUAL", **overrides):
    return FuturesSnapshot(
        **{
            "exchange": "deribit",
            "instrument": instrument,
            "timestamp": NOW.isoformat(),
            "open_interest_usd": Decimal("200"),
            "open_interest_usd_prev": Decimal("100"),
            **overrides,
        }
    )


def test_inverse_future_amount_is_already_usd_and_provider_clock_is_retained():
    item = normalize_deribit_future(inverse(), collected_at=NOW)
    assert item.open_interest_usd == Decimal("37023330")
    assert item.open_interest_usd != Decimal("37023330") * Decimal("81281.87")
    assert item.open_interest_contracts is None
    assert item.native_oi_unit == "USD" and item.native_open_interest == Decimal("37023330")
    assert item.provider_timestamp == datetime.fromtimestamp(1792809600.870, timezone.utc)
    assert item.expiry == "2026-11-27" and item.funding_rate is None
    assert item.normalization_version == FUTURES_OI_VERSION


def test_book_option_uses_the_same_documented_provider_clock():
    quote = normalize_deribit_option(
        inverse(instrument_name="BTC-27NOV26-80000-C", quote_currency="BTC")
    )
    assert quote.provider_timestamp == datetime.fromtimestamp(1792809600.870, timezone.utc)


async def test_http_decimal_parse_and_raw_cache_keep_original_fraction(monkeypatch, tmp_path):
    from app.services.btc_derivatives.sources import http

    content = (
        b'{"result":[{"instrument_name":"BTC-PERPETUAL",'
        b'"open_interest":0.123456789123456789123456789,"mark_price":81281.87}]}'
    )

    def handler(request):
        return httpx.Response(200, content=content, request=request)

    monkeypatch.setattr(
        http,
        "client_for_source",
        lambda *a, **kw: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ),
    )
    spec = PROVIDER_REGISTRY["deribit"]
    endpoint = next(item for item in spec.endpoints if item.name == "future_book")
    cache = LiveSourceCache(tmp_path)
    adapter = PublicProviderAdapter(spec, SourceHttpClient(), cache)
    payload, _, error, _ = await adapter._fetch(endpoint, force=True)
    assert error is None
    live = normalize_deribit_future(payload["result"][0])
    cached = normalize_deribit_future(cache.read_raw("deribit", "future_book", 60)["result"][0])
    assert live.open_interest_usd == Decimal("0.123456789123456789123456789")
    assert cached.open_interest_usd == live.open_interest_usd


@pytest.mark.parametrize("native", ["0", "0.000000000000000123456789123456789"])
def test_real_zero_and_decimal_precision_survive_cache_domain_and_response(tmp_path, native):
    quote = normalize_deribit_future(inverse(open_interest=native), collected_at=NOW)
    cache = LiveSourceCache(tmp_path / "live")
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live", data_timestamp=datetime.now(timezone.utc), perps=[quote]
    )
    cache.write_snapshot(envelope.model_dump(mode="json"))
    restored = LiveSnapshotEnvelope.model_validate(cache.read_snapshot(30))
    value = restored.perps[0].open_interest_usd
    model = row(open_interest_usd=value)
    dto = FuturesRow(
        exchange=model.exchange,
        instrument=model.instrument,
        timestamp=model.timestamp,
        open_interest_usd=model.open_interest_usd,
    )
    assert isinstance(model.open_interest_usd, Decimal)
    assert Decimal(json.loads(dto.model_dump_json())["open_interest_usd"]) == Decimal(native)
    assert value == Decimal(native)


@pytest.mark.parametrize("native", [None, "", "NaN", "Infinity", "-1", True])
def test_invalid_amount_is_unknown_never_zero(native):
    assert amount(native) is None
    assert normalize_deribit_future(inverse(open_interest=native)).open_interest_usd is None


def test_explicit_linear_future_and_unknown_products_have_distinct_units():
    linear = normalize_deribit_future(
        inverse(
            instrument_name="BTC_USDC-27NOV26",
            quote_currency="USDC",
            open_interest="1.25",
        )
    )
    assert linear.open_interest_usd is None
    assert linear.open_interest_quote == Decimal("101602.3375")
    assert linear.quote_currency == "USDC"
    assert linear.native_oi_unit == "BTC"
    unknown = normalize_deribit_future(inverse(instrument_name="UNKNOWN-PERP"))
    assert unknown.open_interest_usd is None and "oi_unit_unverified" in unknown.quality_notes
    unknown = normalize_deribit_future(inverse(quote_currency="USDC"))
    # Conflicting inverse name and linear quote currency cannot establish a unit.
    assert unknown.native_oi_unit is None
    perpetual = normalize_deribit_future(
        inverse(
            instrument_name="BTC_USDC-PERPETUAL",
            quote_currency="USDC",
        )
    )
    assert perpetual.open_interest_usd is None


def test_contract_count_without_multiplier_is_not_assumed_base_coin():
    item = normalize_simple_perp(
        "okx",
        "BTC-USDT-SWAP",
        mark_price="81281.87",
        open_interest_contracts="100",
        native_oi_unit="contracts",
    )
    assert item.native_open_interest == 100 and item.native_oi_unit == "contracts"
    assert item.open_interest_usd is None
    item = normalize_simple_perp(
        "okx",
        "BTC-USDT-SWAP",
        mark_price="81281.87",
        open_interest_contracts="100",
        open_interest_usd="81281.87",
        native_oi_unit="contracts",
    )
    assert item.open_interest_usd == Decimal("81281.87")


def test_zero_mark_cannot_turn_unknown_base_asset_valuation_into_zero_usd_oi():
    item = normalize_binance_perp(
        {"symbol": "BTCUSDT", "markPrice": "0", "indexPrice": "0"},
        open_interest={
            "symbol": "BTCUSDT",
            "openInterest": "12",
            "time": int(NOW.timestamp() * 1000),
        },
        ticker={},
        collected_at=NOW,
    )
    assert item.open_interest_contracts == 12
    assert item.mark_price is None and item.index_price is None
    assert item.open_interest_usd is None
    assert row(mark_price="0").mark_price is None
    # USD-native OI does not need an unrelated price conversion.
    item = normalize_deribit_future(inverse(mark_price="0", open_interest="0"))
    assert item.mark_price is None and item.open_interest_usd == 0


def test_exact_math_does_not_inherit_callers_small_decimal_precision():
    with localcontext() as context:
        context.prec = 6
        assert product("1.123456789012345678901", "81281.87123456789") == Decimal(
            "91316.67006210258738463961362142508889"
        )
        assert total([Decimal("1.123456789012345678901"), Decimal("1000000000000")]) == Decimal(
            "1000000000001.123456789012345678901"
        )


def test_provider_sum_keeps_multiple_contracts_and_dedupes_by_contract():
    a, b = row(), row("BTC-27NOV26", open_interest_usd="300", open_interest_usd_prev="200")
    old = replace(a, timestamp="2026-10-23T00:00:00Z", open_interest_usd="999999")
    values = [a, b, old, a, row(exchange="okx", open_interest_usd="100")]
    result = futures_metrics(values, price_change_pct=0.01)
    assert result["aggregate_oi_usd"] == Decimal("600")
    assert result["open_interest_distribution"] == {"deribit": 5 / 6, "okx": 1 / 6}
    assert result["oi_coverage"]["unique_rows"] == 3
    assert result["oi_coverage"]["excluded_rows"] == 2
    assert unique_futures(list(reversed(values))) == unique_futures(values)


def test_conflicting_equal_clock_is_excluded_and_change_needs_complete_cohort():
    a, b = row(), row("BTC-27NOV26")
    conflict = replace(a, open_interest_usd="99999")
    assert unique_futures([a, conflict, b]) == [b]
    assert aggregate_oi_change_pct([a, conflict, b]) is None
    assert aggregate_oi_change_pct([a, replace(b, open_interest_usd_prev=None)]) is None
    assert aggregate_oi_change_pct([a, b]) == 1.0
    result = futures_metrics([row(open_interest_usd=None)], price_change_pct=0.03)
    assert result["aggregate_oi_usd"] is None
    assert result["price_oi_regime"]["state"] == "data_insufficient"


def test_funding_does_not_double_count_duplicates_or_include_dated_future():
    a = row(
        funding_rate=0.0001,
        funding_period_minutes=480,
        funding_rate_kind="current_period",
        funding_contract_version="funding-period.v1",
    )
    b = row("BTC-27NOV26", expiry="2026-11-27", funding_rate=0.99)
    result = futures_metrics([a, a, b], price_change_pct=None)
    assert result["average_funding_rate"] == 0.0001


def legacy_payload():
    analysis = build_market_state(
        price_oi_state="price_up_oi_up",
        funding_state="positive_hot",
        iv_state="iv_high",
        skew_state="put_skew_high",
        wall_movement={"call_wall": "stable"},
        max_pain_movement="stable",
        data_quality_status="live",
        hedge_cost_state="expensive",
    )
    return {
        "generated_at": NOW.isoformat(),
        "data_timestamp": NOW.isoformat(),
        "snapshot_state": "live",
        "joint_analysis": analysis,
        "futures": {
            "rows": [
                {
                    "exchange": "deribit",
                    "instrument": "BTC-27NOV26",
                    "timestamp": NOW.isoformat(),
                    "mark_price": "81281.87",
                    "funding_rate": 0.0001,
                    "open_interest_usd": "3009338753127.1",
                }
            ],
            "metrics": {"aggregate_oi_usd": "3009338753127.1"},
            "charts": {
                "exchange_crowding_snapshot": {
                    "id": "exchange_crowding_snapshot",
                    "title": "持仓与资金费率",
                    "status": "ok",
                    "datasets": [
                        {"label": "OI", "data": [3009338753127.1]},
                        {"label": "Funding", "data": [0.0001]},
                    ],
                }
            },
        },
        "options": {
            "metrics": {
                "retained": "original",
                "constant_maturity_protection_cost": {
                    "contract_version": "bounded-option-protection.v1"
                },
            },
            "charts": {},
        },
    }


def test_legacy_read_projection_removes_oi_vote_but_keeps_options_prices_and_clocks():
    payload = legacy_payload()
    original = deepcopy(payload)
    result, changed = project_cached_oi(payload)
    assert changed and payload == original
    assert result["options"] == payload["options"]
    for name in ("generated_at", "data_timestamp"):
        assert result[name] == payload[name]
    r = result["futures"]["rows"][0]
    assert r["mark_price"] == "81281.87" and r["funding_rate"] == 0.0001
    assert r["open_interest_usd"] is None
    assert result["futures"]["metrics"]["aggregate_oi_usd"] is None
    assert result["futures"]["charts"]["exchange_crowding_snapshot"]["datasets"] == [
        {"label": "OI", "data": [None]},
        {"label": "Funding", "data": [0.0001]},
    ]
    analysis = result["joint_analysis"]
    assert "price_up_oi_up" not in analysis["helps_long"]
    assert analysis["overview"]["direction"] == "bearish"
    assert analysis["overview"]["coverage"] == "partial"
    assert analysis["evidence_groups"]["futures"]["tone"] == "data_insufficient"
    assert project_cached_oi(result)[0] == result


def test_current_projection_is_zero_copy_and_legacy_all_null_chart_gets_empty_state():
    payload = legacy_payload()
    payload["futures"]["metrics"]["oi_contract_version"] = FUTURES_OI_VERSION
    result, changed = project_cached_oi(payload)
    assert result is payload and not changed
    payload["futures"]["metrics"] = {}
    payload["futures"]["charts"]["exchange_crowding_snapshot"]["datasets"].pop()
    result, _ = project_cached_oi(payload)
    assert (
        result["futures"]["charts"]["exchange_crowding_snapshot"]["status"] == "data_insufficient"
    )


async def test_old_normalized_cache_is_quarantined_without_network_or_file_rewrite(tmp_path):
    quote = normalize_deribit_future(inverse(), collected_at=NOW)
    quote.normalization_version = None
    cache = LiveSourceCache(tmp_path / "live")
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live", data_timestamp=datetime.now(timezone.utc), perps=[quote]
    )
    cache.write_snapshot(envelope.model_dump(mode="json"))
    files = {str(p): p.read_bytes() for p in tmp_path.rglob("*.json")}
    collector = LiveCollector(cache=cache)
    collector.collect = AsyncMock(side_effect=AssertionError("GET must not fetch"))
    restored = await collector.snapshot(allow_network=False)
    assert restored.snapshot_state == "stale"
    assert LEGACY_OI_REASON in restored.missing_reasons
    assert restored.perps[0].open_interest_usd is None
    assert restored.perps[0].mark_price == quote.mark_price
    assert {str(p): p.read_bytes() for p in tmp_path.rglob("*.json")} == files
    assert quarantine_snapshot_oi(restored).missing_reasons == restored.missing_reasons
    collector.collect.assert_not_awaited()


@pytest.mark.parametrize("current", [False, True])
async def test_published_read_refreshes_only_legacy_and_keeps_fast_valid_cache(
    monkeypatch, current
):
    from app.services.btc_derivatives import live_service

    payload = legacy_payload()
    if current:
        payload["futures"]["metrics"]["oi_contract_version"] = FUTURES_OI_VERSION
    # Isolate OI recovery with current funding, index and source-clock contracts.
    payload["data_clock_version"] = "btc-source-clock.v1"
    payload["data_quality"] = {"option_iv": {"version": "option-iv-unit.v1", "status": "verified"}}
    payload["futures"]["metrics"]["funding_contract_version"] = "funding-period.v1"
    payload["futures"]["rows"][0].update(
        input_contract_version="deribit-btc-inverse.v1", quote_currency="USD", oi_currency="USD"
    )
    original = deepcopy(payload)

    @asynccontextmanager
    async def session():
        yield object()

    repo = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(
            return_value=SimpleNamespace(payload_json=payload),
        )
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repo)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "fresh")
    collector = SimpleNamespace(snapshot=AsyncMock())
    service = BtcDerivativesLiveService(collector=collector)
    service.enqueue_refresh = Mock()
    response = await service.dashboard()
    assert response.cache_state == ("fresh" if current else "stale")
    assert service.enqueue_refresh.call_count == (0 if current else 1)
    collector.snapshot.assert_not_awaited()
    assert payload == original
