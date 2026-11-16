"""Native OI comparisons must not turn price effects or arbitrary history into flow."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.schemas.btc_contract_oi import ContractOiComparison
from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope, NormalizedPerpSnapshot
from app.services.btc_derivatives.archive import DerivativesArchive
from app.services.btc_derivatives.contract_oi_archive import read_native_oi_history
from app.services.btc_derivatives.contract_oi_history import native_point, pair_contract_oi
from app.services.btc_derivatives.futures_read_model import futures_read_rows, futures_snapshots
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime(2026, 10, 29, 8, tzinfo=timezone.utc)
DIGEST = "a" * 64


def oi_row(clock=NOW, **changes):
    fields = dict(
        provider="bybit",
        instrument="BTCUSDT",
        native_open_interest="100",
        native_oi_unit="BTC",
        normalization_version="futures-oi.v2",
        mark_price="1000",
        open_interest_usd="100000",
        provider_timestamp=clock,
        collected_at=clock,
        field_timestamps={"native_open_interest": clock},
    )
    return NormalizedPerpSnapshot(**(fields | changes))


def comparison_fixture(provider="okx", instrument="BTC-USDT-SWAP", **changes):
    return ContractOiComparison(
        **(
            dict(
                provider=provider,
                instrument=instrument,
                unit="contracts",
                measure="contract_count",
                source_field="open_interest.oi",
                clock_basis="source",
                start_at=NOW - timedelta(hours=24),
                end_at=NOW,
                start_value="100",
                end_value="100",
                start_archive_hash=DIGEST,
            )
            | changes
        )
    ).model_dump(mode="json")


def records(*rows):
    return [{**row.model_dump(mode="json"), "archive_content_hash": DIGEST} for row in rows]


def pair(now, *previous):
    return pair_contract_oi([now], records(*previous), as_of=NOW)[0].oi_comparison


def test_price_increase_alone_is_not_native_oi_growth():
    previous = oi_row(NOW - timedelta(hours=24), mark_price="500", open_interest_usd="50000")
    current = oi_row()
    original = deepcopy((current, previous))
    result = pair(current, previous)
    assert result.change_pct == 0 and result.unit == "BTC"
    assert (current, previous) == original and current.oi_comparison is None
    assert result.start_archive_hash == DIGEST


@pytest.mark.parametrize(
    "unit,provider,instrument,measure",
    [
        ("contracts", "okx", "BTC-USD-SWAP", "contract_count"),
        ("USD", "deribit", "BTC-25DEC26", "inverse_face_value"),
        ("BTC", "deribit", "BTC_USDC-25DEC26", "base_quantity"),
    ],
)
def test_native_contract_definitions_not_derived_usd(provider, instrument, unit, measure):
    extra = dict(provider=provider, instrument=instrument, native_oi_unit=unit)
    if provider == "okx":
        extra["field_sources"] = {"native_open_interest": "open_interest_usd.oi"}
    if provider == "deribit":
        extra.update(expiry="2026-12-25", instrument_type="future")
    old = oi_row(NOW - timedelta(hours=24), **extra)
    result = pair(oi_row(native_open_interest="125", **extra), old)
    assert result.change_pct == Decimal("0.25") and result.measure == measure


@pytest.mark.parametrize(
    "change",
    [
        {"provider": "bitget"},
        {"instrument": "ETHUSDT"},
        {"expiry": "2026-12-25"},
        {"native_oi_unit": "USD"},
        {"normalization_version": None},
        {"retained_fields": {"open_interest_usd": NOW - timedelta(hours=24)}},
        {"native_open_interest": "0"},
        {"native_open_interest": None},
        {"field_timestamps": {}, "provider_timestamp": None},
    ],
)
def test_unmatched_or_unverifiable_previous_is_not_a_pair(change):
    assert pair(oi_row(), oi_row(NOW - timedelta(hours=24), **change)) is None


def test_invalid_raw_historical_decimal_is_rejected_without_losing_current_row():
    old = records(oi_row(NOW - timedelta(hours=24)))[0]
    old["native_open_interest"] = "NaN"
    result = pair_contract_oi([oi_row()], [old], as_of=NOW)
    assert result[0].oi_comparison is None and result[0].open_interest_usd == Decimal("100000")
    old["native_open_interest"] = 100.1
    assert pair_contract_oi([oi_row()], [old], as_of=NOW)[0].oi_comparison is None


def test_native_field_change_is_not_paired_by_quantity_unit_alone():
    old = oi_row(
        NOW - timedelta(hours=24),
        provider="bitget",
        field_sources={"native_open_interest": "ticker.holdingAmount"},
    )
    new = oi_row(
        provider="bitget",
        field_sources={"native_open_interest": "open_interest.data.openInterestList.size"},
    )
    assert pair(new, old) is None


def test_conflicting_same_clock_and_distant_or_retained_current_are_unknown():
    old = oi_row(NOW - timedelta(hours=24))
    assert (
        pair(oi_row(), old, old.model_copy(update={"native_open_interest": Decimal(200)})) is None
    )
    assert pair(oi_row(), oi_row(NOW - timedelta(hours=25))) is None
    assert pair(oi_row(retained_fields={"native_open_interest": NOW}), old) is None
    assert pair(oi_row(NOW - timedelta(hours=3)), old) is None


def test_sample_interval_is_explicit_zero_end_is_real_and_zero_base_is_not():
    old = oi_row(NOW - timedelta(hours=24, minutes=7))
    result = pair(oi_row(native_open_interest="0"), old)
    assert result.change_pct == -1 and result.end_at - result.start_at == timedelta(
        hours=24, minutes=7
    )
    payload = result.model_dump(mode="json")
    assert payload["start_value"] == "100" and payload["end_value"] == "0"
    with pytest.raises(ValueError, match="ratio_mismatch"):
        ContractOiComparison.model_validate(payload | {"change_pct": "0.1"})


def test_binance_premium_clock_cannot_stand_in_for_oi_and_hyperliquid_needs_receipt():
    assert native_point(oi_row(provider="binance_futures", field_timestamps={})) is None
    hyper = oi_row(
        provider="hyperliquid", instrument="BTC-PERP", provider_timestamp=None, field_timestamps={}
    )
    assert native_point(hyper) is None
    hyper.field_timestamps["native_oi_received_at"] = NOW
    assert native_point(hyper).clock_basis == "received"


def test_verified_archive_is_read_only_bounded_and_detects_corruption(tmp_path, caplog):
    archive = DerivativesArchive(tmp_path / "archive")
    old = oi_row(NOW - timedelta(hours=24))
    written = archive.append(
        provider="multi_provider",
        underlying="BTC",
        data_type="perp_snapshot_15m",
        captured_at=old.collected_at,
        records=[old.model_dump(mode="json")],
    )
    original = {p: p.read_bytes() for p in archive.root.rglob("*") if p.is_file()}
    history = read_native_oi_history(archive.root, [oi_row()])
    assert pair_contract_oi([oi_row()], history, as_of=NOW)[0].oi_comparison is not None
    assert {p: p.read_bytes() for p in archive.root.rglob("*") if p.is_file()} == original
    written.path.write_bytes(b"not gzip")
    assert read_native_oi_history(archive.root, [oi_row()]) == []
    assert "native_oi_history_unavailable" in caplog.text
    missing = tmp_path / "not-created"
    assert read_native_oi_history(missing, [oi_row()]) == [] and not missing.exists()


def test_archive_hash_mismatch_does_not_produce_a_comparison(tmp_path, caplog):
    import gzip
    import json

    archive = DerivativesArchive(tmp_path)
    old = oi_row(NOW - timedelta(hours=24))
    written = archive.append(
        provider="multi_provider",
        underlying="BTC",
        data_type="perp_snapshot_15m",
        captured_at=old.collected_at,
        records=[old.model_dump(mode="json")],
    )
    with gzip.open(written.path, "rt", encoding="utf-8") as f:
        payload = json.load(f)
    payload["records"][0]["native_open_interest"] = "2"
    with gzip.open(written.path, "wt", encoding="utf-8") as f:
        json.dump(payload, f)
    assert read_native_oi_history(archive.root, [oi_row()]) == []
    assert "hash_mismatch" in caplog.text


@pytest.mark.asyncio
async def test_collector_publishes_comparison_without_archiving_it_as_a_new_observation(
    tmp_path, monkeypatch
):
    import app.services.btc_derivatives.sources.collector as module

    archive = DerivativesArchive(tmp_path / "archive")
    clock = datetime.now(timezone.utc)
    previous = oi_row(clock - timedelta(hours=24))
    archive.append(
        provider="multi_provider",
        underlying="BTC",
        data_type="perp_snapshot_15m",
        captured_at=previous.collected_at,
        records=[previous.model_dump(mode="json")],
    )
    current = oi_row(clock, native_open_interest="125")
    collector = LiveCollector(cache=LiveSourceCache(tmp_path / "cache"), archive=archive)
    collector.adapters = {
        "bybit": SimpleNamespace(
            collect=AsyncMock(
                return_value=AdapterResult(
                    provider="bybit", perps=[current], endpoint_total=1, endpoint_success=1
                )
            )
        )
    }
    monkeypatch.setattr(module.settings, "btc_derivatives_live_enabled", True)
    result = await collector.collect()
    assert result.perps[0].oi_comparison.change_pct == Decimal("0.25")
    assert current.oi_comparison is None
    stored = archive.read_records(data_type="perp_snapshot_15m")
    assert all(r.get("oi_comparison") is None for r in stored)
    dashboard = _empty_dashboard(
        result,
        expiry_mode="constant_maturity",
        maturity_bucket="60D",
        window=None,
        strike_range_pct="30",
    )
    assert dashboard.futures.rows[0].oi_comparison.change_pct == Decimal("0.25")
    assert dashboard.futures.metrics["aggregate_oi_change_pct"] is None


@pytest.mark.asyncio
async def test_cached_clockless_hyperliquid_payload_keeps_original_receipt(tmp_path):
    cache = LiveSourceCache(tmp_path)
    payload = [{"universe": [{"name": "BTC"}]}, [{"openInterest": "10", "markPx": "100"}]]
    cache.write_raw("hyperliquid", "meta_and_contexts", payload)
    adapter = PublicProviderAdapter(
        PROVIDER_REGISTRY["hyperliquid"],
        SimpleNamespace(record_success=lambda *_: None, record_failure=lambda *_: None),
        cache,
    )
    first = await adapter.collect()
    second = await adapter.collect()
    a, b = native_point(first.perps[0]), native_point(second.perps[0])
    assert a.clock == b.clock and a.clock_basis == b.clock_basis == "received"


def test_read_model_exposes_native_comparison_but_never_fills_legacy_usd_change():
    source = pair_contract_oi([oi_row()], records(oi_row(NOW - timedelta(hours=24))), as_of=NOW)
    output, _ = futures_read_rows(futures_snapshots(source), as_of=NOW.date())
    assert output[0]["oi_comparison"].change_pct == 0
    assert output[0]["oi_change_pct"] is None
    envelope = LiveSnapshotEnvelope(snapshot_state="live", perps=source, data_timestamp=NOW)
    dashboard = _empty_dashboard(
        envelope,
        expiry_mode="constant_maturity",
        maturity_bucket="60D",
        window=None,
        strike_range_pct="30",
    )
    assert (
        dashboard.model_dump(mode="json")["futures"]["rows"][0]["oi_comparison"]["change_pct"]
        == "0"
    )
