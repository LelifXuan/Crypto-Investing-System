"""Readout resilience must not invent observations, conversions or current votes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.config import settings
from app.schemas.btc_derivatives import FuturesRow
from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope, NormalizedPerpSnapshot
from app.services.btc_derivatives.futures_metrics import aggregate_open_interest, futures_metrics
from app.services.btc_derivatives.futures_read_model import (
    current_futures_rows,
    futures_read_rows,
    futures_snapshots,
)
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.sources.adapters import AdapterResult
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.perpetual_retention import (
    expire_retained_fields,
    retain_perpetuals,
)

NOW = datetime.now(timezone.utc).replace(microsecond=0)
BEFORE = NOW - timedelta(minutes=5)


def row(clock=BEFORE, **kwargs):
    values = dict(
        provider="okx",
        instrument="BTC-USD-SWAP",
        input_contract_version="okx-btc-swaps.v1",
        quote_currency="USD",
        oi_currency="USD",
        mark_price="100",
        index_price="101",
        funding_rate=-0.0002,
        funding_period_minutes=480,
        funding_rate_kind="current_period",
        funding_contract_version="funding-period.v1",
        open_interest_usd="1000.123456789123456789",
        native_open_interest="10",
        open_interest_contracts="10",
        native_oi_unit="contracts",
        normalization_version="futures-oi.v2",
        provider_timestamp=clock,
        collected_at=clock,
        field_timestamps={
            name: clock
            for name in ("mark_price", "index_price", "funding_rate", "open_interest_usd")
        },
        field_sources={"mark_price": "ticker.markPrice", "index_price": "ticker.indexPrice"},
    )
    return NormalizedPerpSnapshot(**(values | kwargs))


def retain(current, previous, as_of=NOW):
    return retain_perpetuals(current, previous, as_of=as_of, max_age_seconds=7200)


def test_partial_failure_preserves_reported_amount_without_overwriting_current_quantity():
    old = row()
    new = row(
        NOW,
        mark_price="200",
        index_price="201",
        open_interest_usd=None,
        native_open_interest="99",
        open_interest_contracts="99",
        funding_rate=0,
    )
    originals = deepcopy((old, new))
    result = retain([new], [old])[0]
    assert result.mark_price == 200 and result.index_price == 201 and result.funding_rate == 0
    assert result.open_interest_usd == Decimal("1000.123456789123456789")
    assert result.native_open_interest == result.open_interest_contracts == 99
    assert "mark_price" not in result.retained_fields
    assert result.retained_fields["open_interest_usd"] == BEFORE
    assert result.field_timestamps["open_interest_usd"] == BEFORE
    assert (old, new) == originals


def test_a_new_mark_without_index_never_borrows_an_old_index():
    result = retain([row(NOW, mark_price="200", index_price=None)], [row()])[0]
    assert result.mark_price == 200 and result.index_price is None
    assert "mark_price" not in result.retained_fields


def test_old_mark_does_not_retimestamp_a_new_oi_from_a_legacy_single_clock_packet():
    current = row(NOW, mark_price=None, field_timestamps={}, field_sources={})
    result = retain([current], [row()])[0]
    assert result.provider_timestamp == BEFORE
    assert result.field_timestamps["open_interest_usd"] == NOW
    assert "open_interest_usd" not in result.retained_fields


def test_missing_provider_is_retained_but_expired_contracts_are_not_resurrected():
    expired = row(
        instrument="BTC-OLD",
        instrument_type="future",
        expiry=(NOW.date() - timedelta(days=1)).isoformat(),
    )
    result = retain([], [row(), expired])
    assert len(result) == 1
    assert result[0].provider_timestamp == BEFORE
    assert result[0].retained_fields["mark_price"] == BEFORE


def test_valid_provider_list_does_not_resurrect_an_omitted_contract():
    other = row(instrument="BTC-OTHER")
    result = retain([row(NOW)], [row(), other])
    assert len(result) == 1 and not result[0].retained_fields


@pytest.mark.parametrize(
    "field,value",
    [
        ("provider", "bybit"),
        ("instrument", "BTC-USDT-SWAP"),
        ("expiry", "2027-01-01"),
        ("instrument_type", "future"),
    ],
)
def test_no_cross_product_or_contract_roll_substitution(field, value):
    new = row(NOW, mark_price=None, open_interest_usd=None, funding_rate=None, **{field: value})
    result = retain([new], [row()])
    # A different failed provider may retain its own old row, but cannot fill new.
    target = next(r for r in result if getattr(r, field) == value)
    assert target.mark_price is None and target.open_interest_usd is None


@pytest.mark.parametrize("age,available", [(7200, True), (7201, False), (-30, True), (-31, False)])
def test_retention_uses_original_observation_boundaries(age, available):
    old = row(NOW - timedelta(seconds=age))
    assert bool(retain([], [old])) is available


def test_repeated_cache_publication_does_not_extend_the_old_observation_lifetime():
    first = retain([], [row(NOW - timedelta(seconds=7100))])[0]
    assert not retain([], [first], as_of=NOW + timedelta(seconds=101))


def test_conflicting_old_copies_do_not_get_arbitrarily_selected():
    assert not retain([], [row(), row(open_interest_usd="2")])
    assert len(retain([], [row(), row()])) == 1


def test_legacy_oi_and_last_trade_are_not_promoted_to_verified_old_values():
    old = row(provider="bitget", normalization_version=None, field_sources={}, funding_rate=None)
    result = retain([], [old])
    assert not result  # no verified price/OI/rate to retain


def test_real_zero_is_retained_and_unknown_funding_source_clock_stays_unknown():
    old = row(
        open_interest_usd="0", field_timestamps={}, field_sources={"funding_rate": "funding.rate"}
    )
    result = retain([], [old])[0]
    assert result.open_interest_usd == 0
    assert "funding_rate" not in result.field_timestamps
    assert result.retained_fields["funding_rate"] == BEFORE


def test_old_readouts_do_not_enter_current_metrics_charts_or_oi_change():
    old = retain([], [row()])[0]
    models = futures_snapshots(
        [
            old,
            row(
                NOW,
                provider="deribit",
                instrument="BTC-PERPETUAL",
                open_interest_usd="200",
                funding_rate=0.0001,
            ),
        ]
    )
    models[0] = replace(models[0], open_interest_usd_prev="100")
    metrics = futures_metrics(models, price_change_pct=0.01)
    assert metrics["aggregate_oi_usd"] == aggregate_open_interest(models) == 200
    assert metrics["average_funding_rate"] == metrics["funding_median"] == 0.0001
    assert metrics["aggregate_oi_change_pct"] is None
    assert metrics["oi_coverage"]["retained_amount_rows"] == 1
    rows, _ = futures_read_rows(models, as_of=NOW.date())
    old_row = next(r for r in rows if r["exchange"] == "okx")
    assert old_row["basis_pct"] == pytest.approx(-1 / 101)
    assert "basis_pct" in old_row["retained_fields"]
    assert old_row["field_timestamps"]["basis_pct"] == BEFORE
    masked = next(r for r in current_futures_rows(rows) if r["exchange"] == "okx")
    assert (
        masked["open_interest_usd"] is None
        and masked["funding_rate"] is None
        and masked["basis_pct"] is None
    )
    assert old_row["open_interest_usd"] is not None


def test_futures_basis_and_metrics_do_not_depend_on_an_option_chain():
    envelope = LiveSnapshotEnvelope(snapshot_state="live", data_timestamp=NOW, perps=[row(NOW)])
    dashboard = _empty_dashboard(
        envelope,
        expiry_mode="constant_maturity",
        maturity_bucket="60D",
        window=None,
        strike_range_pct="30",
    )
    assert dashboard.futures.rows[0].basis_pct == pytest.approx(-1 / 101)
    assert dashboard.futures.metrics["aggregate_oi_usd"] == Decimal("1000.123456789123456789")
    assert not dashboard.options.chain


def test_published_read_copy_expires_old_fields_without_mutating_stored_payload():
    old = retain([], [row()])[0]
    rows, _ = futures_read_rows(futures_snapshots([old]), as_of=NOW.date())
    payload = deepcopy(rows)
    models = [FuturesRow.model_validate(r) for r in rows]
    assert expire_retained_fields(
        models, as_of=BEFORE + timedelta(seconds=7201), max_age_seconds=7200
    )
    assert (
        models[0].mark_price is None
        and models[0].open_interest_usd is None
        and models[0].basis_pct is None
    )
    assert not models[0].retained_fields
    assert rows == payload


@pytest.mark.asyncio
async def test_published_context_expiry_is_read_only_and_does_not_enqueue_or_fetch(monkeypatch):
    from test_btc_futures_oi_contract import legacy_payload

    from app.services.btc_derivatives import live_service

    payload = legacy_payload()
    payload["futures"]["metrics"]["oi_contract_version"] = "futures-oi.v2"
    payload["futures"]["rows"][0]["retained_fields"] = {
        "open_interest_usd": (NOW - timedelta(hours=3)).isoformat(),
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
    service = live_service.BtcDerivativesLiveService(
        collector=SimpleNamespace(snapshot=AsyncMock())
    )
    service.enqueue_refresh = Mock(side_effect=AssertionError("context reads do not enqueue"))
    result = await service.read_published_dashboard()
    assert result.cache_state == "stale" and result.futures.rows[0].open_interest_usd is None
    assert result.futures.rows[0].oi_change_pct is None
    service.collector.snapshot.assert_not_awaited()
    assert payload == original


@pytest.mark.asyncio
async def test_normalized_cache_fallback_expires_values_without_mutating_observations():
    from app.services.btc_derivatives.live_service import BtcDerivativesLiveService

    before = NOW - timedelta(hours=3)
    old = row(before)
    old.retained_fields = {
        name: before
        for name in (
            "mark_price",
            "index_price",
            "funding_rate",
            "open_interest_usd",
            "open_interest_contracts",
            "native_open_interest",
        )
    }
    envelope = LiveSnapshotEnvelope(snapshot_state="stale", data_timestamp=before, perps=[old])
    original = envelope.model_dump(mode="json")
    collector = SimpleNamespace(snapshot=AsyncMock(return_value=envelope))
    service = BtcDerivativesLiveService(collector=collector)
    service._read_published_dashboard = AsyncMock(return_value=(None, "missing"))
    service._publish_dashboard = AsyncMock()
    result = await service.dashboard()
    assert result.futures.rows[0].mark_price is None
    assert result.futures.rows[0].open_interest_usd is None
    assert result.futures.rows[0].basis_pct is None
    assert result.hedge_context["spot_price"] is None
    assert envelope.model_dump(mode="json") == original
    collector.snapshot.assert_awaited_once_with(force=False, allow_network=False)
    service._publish_dashboard.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("all_failed", [False, True])
async def test_collector_preserves_read_view_but_archives_only_new_observations(
    tmp_path, monkeypatch, all_failed
):
    monkeypatch.setattr(settings, "btc_derivatives_live_enabled", True)
    cache = LiveSourceCache(tmp_path / "cache")
    cache.write_snapshot(
        LiveSnapshotEnvelope(
            snapshot_state="live", data_timestamp=BEFORE, perps=[row()]
        ).model_dump(mode="json")
    )
    new = row(
        NOW,
        mark_price="200",
        open_interest_usd=None,
        native_open_interest=None,
        open_interest_contracts=None,
    )
    result = AdapterResult(
        provider="okx",
        endpoint_total=2,
        endpoint_success=0 if all_failed else 1,
        perps=[] if all_failed else [new],
    )
    archive = Mock(root=tmp_path / "archive")
    collector = LiveCollector(cache=cache, archive=archive)
    collector.adapters = {"okx": Mock(collect=AsyncMock(return_value=result))}
    snapshot = await collector.collect(force=True)
    assert snapshot.perps[0].open_interest_usd == Decimal("1000.123456789123456789")
    assert snapshot.perps[0].retained_fields["open_interest_usd"] == BEFORE
    health = next(s for s in snapshot.source_status if s.provider == "okx")
    if all_failed:
        assert snapshot.snapshot_state == "stale" and snapshot.data_timestamp == BEFORE
        assert health.status == "failed" and health.cache_state == "retained"
        archive.append.assert_not_called()
    else:
        assert snapshot.snapshot_state == "live" and snapshot.data_timestamp > BEFORE
        assert health.status == "partial" and health.cache_state == "partial_retained"
        saved = next(
            call.kwargs
            for call in archive.append.call_args_list
            if call.kwargs["data_type"] == "perp_snapshot_15m"
        )
        assert saved["records"][0]["open_interest_usd"] is None
        assert not saved["records"][0]["retained_fields"]
