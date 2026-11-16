"""Binance identity, native clocks, exact quote amounts and immutable recovery."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_btc_binance_funding import NOW, TS, premium

from app.schemas.btc_derivatives import FuturesRow
from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_oi_projection import quarantine_snapshot_oi
from app.services.btc_derivatives.cached_quote_projection import (
    LEGACY_QUOTE_REASON,
    project_cached_quote,
)
from app.services.btc_derivatives.futures_metrics import futures_metrics
from app.services.btc_derivatives.futures_read_model import (
    current_futures,
    futures_read_rows,
    futures_snapshots,
)
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.models import FuturesSnapshot
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.binance_inputs import BINANCE_INPUT_VERSION
from app.services.btc_derivatives.sources.normalizer import normalize_binance_perp
from app.services.btc_derivatives.sources.perpetual_inputs import perpetual_gaps
from app.services.btc_derivatives.sources.perpetual_retention import (
    expire_retained_fields,
    retain_perpetuals,
)
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY


def packets():
    return {
        "premium_index": premium(),
        "open_interest": {
            "symbol": "BTCUSDT",
            "openInterest": "1.23456789123456789",
            "time": TS - 1000,
        },
        "ticker_24h": {
            "symbol": "BTCUSDT",
            "quoteVolume": "123456789.123456789",
            "closeTime": TS - 2000,
        },
    }


def normalize(data=None, receipts=None):
    data = packets() if data is None else data
    return normalize_binance_perp(
        data.get("premium_index"),
        open_interest=data.get("open_interest"),
        ticker=data.get("ticker_24h"),
        collected_at=NOW,
        received_at=receipts,
    )


def dashboard(row):
    return _empty_dashboard(
        LiveSnapshotEnvelope(snapshot_state="live", data_timestamp=NOW, perps=[row]),
        expiry_mode="fixed",
        maturity_bucket="60D",
        window=None,
        strike_range_pct="30",
    ).model_dump(mode="json")


def test_quote_notional_retains_decimal_and_each_native_clock_through_response():
    raw = packets()
    before = deepcopy(raw)
    with localcontext() as ctx:
        ctx.prec = 6
        row = normalize(raw)
    assert row.open_interest_quote == Decimal("98765.43129876543120000")
    assert row.open_interest_usd is None and row.volume_24h_usd is None
    assert row.volume_24h_quote == Decimal("123456789.123456789")
    assert row.field_timestamps["native_open_interest"] == NOW - timedelta(seconds=1)
    assert row.field_timestamps["open_interest_quote"] == NOW - timedelta(seconds=1)
    assert row.field_timestamps["mark_price"] == NOW
    assert row.field_timestamps["volume_24h_quote"] == NOW - timedelta(seconds=2)
    payload = dashboard(row)
    dto = FuturesRow.model_validate(payload["futures"]["rows"][0])
    assert (
        dto.open_interest_quote == row.open_interest_quote
        and dto.native_open_interest == row.native_open_interest
    )
    assert dto.quote_currency == "USDT" and dto.input_contract_version == BINANCE_INPUT_VERSION
    assert payload["futures"]["metrics"]["aggregate_oi_usd"] is None
    assert raw == before


@pytest.mark.parametrize(
    "endpoint,field",
    [
        ("premium_index", "mark_price"),
        ("open_interest", "native_open_interest"),
        ("ticker_24h", "volume_24h_quote"),
    ],
)
@pytest.mark.parametrize("bad", [None, "ETHUSDT", "btcusdt", "BTCUSD"])
def test_every_endpoint_requires_exact_identity_independently(endpoint, field, bad):
    data = packets()
    data[endpoint]["symbol"] = bad
    row = normalize(data)
    assert getattr(row, field) is None
    if endpoint != "premium_index":
        assert row.mark_price == 80000
    if endpoint != "open_interest":
        assert row.native_open_interest is not None
    if endpoint == "ticker_24h":
        assert row.open_interest_quote is not None
    else:
        assert row.open_interest_quote is None


@pytest.mark.parametrize(
    "bad", [None, {}, [], {"code": -1000, "symbol": "BTCUSDT", "openInterest": "1", "time": TS}]
)
def test_invalid_packets_preserve_independent_price(bad):
    data = packets()
    data["open_interest"] = bad
    row = normalize(data)
    assert row.mark_price == 80000 and row.native_open_interest is None


@pytest.mark.parametrize("value", [None, "NaN", "Infinity", "-1", True, 1.2, "1e999", " "])
def test_invalid_quantity_is_unknown_not_zero(value):
    data = packets()
    data["open_interest"]["openInterest"] = value
    row = normalize(data)
    assert row.native_open_interest is None and row.open_interest_quote is None
    assert row.mark_price == 80000


@pytest.mark.parametrize(
    "offset,paired",
    [(-60000, True), (-60001, False), (-600000, False), (30000, True), (30001, False)],
)
def test_clock_pair_and_future_receipt_boundaries(offset, paired):
    data = packets()
    data["open_interest"]["time"] = TS + offset
    row = normalize(data)
    assert (row.open_interest_quote is not None) == paired
    assert (row.native_open_interest is not None) == (offset <= 30000)


def test_old_receipts_not_current_wall_clock_pairing_and_zero_is_available():
    raw = packets()
    raw["open_interest"]["openInterest"] = raw["ticker_24h"]["quoteVolume"] = "0"
    receipts = {name: NOW for name in raw}
    row = normalize(raw, receipts)
    assert row.native_open_interest == row.open_interest_quote == row.volume_24h_quote == 0
    assert "open_interest_quote" not in perpetual_gaps("binance_futures", [row])
    receipts.pop("open_interest")
    unknown = normalize(raw, receipts)
    assert unknown.native_open_interest is None and unknown.mark_price == 80000


def test_adapter_preserves_receipts_and_native_quantity_when_mark_cannot_pair():
    data = packets()
    data["open_interest"]["time"] = TS - 600000
    result = AdapterResult(provider="binance_futures")
    PublicProviderAdapter(PROVIDER_REGISTRY["binance_futures"], None, None)._normalize(
        data, result, received_at={name: NOW for name in data}
    )
    row = result.perps[0]
    assert row.native_open_interest is not None and row.open_interest_quote is None
    assert row.field_timestamps["native_open_interest"] == NOW - timedelta(minutes=10)
    assert "BTCUSDT.open_interest_quote" in perpetual_gaps("binance_futures", result.perps)


def test_retained_notional_does_not_overwrite_fresh_quantity_or_fresh_inputs():
    old = normalize()
    raw = packets()
    raw["premium_index"]["time"] = TS + 120000
    raw["open_interest"]["time"] = TS + 50000
    raw["open_interest"]["openInterest"] = "2"
    new = normalize_binance_perp(
        raw["premium_index"],
        open_interest=raw["open_interest"],
        ticker=raw["ticker_24h"],
        collected_at=NOW + timedelta(minutes=2),
    )
    retained = retain_perpetuals(
        [new], [old], as_of=NOW + timedelta(minutes=2), max_age_seconds=3600
    )[0]
    assert (
        retained.native_open_interest == 2
        and retained.open_interest_quote == old.open_interest_quote
    )
    assert (
        "open_interest_quote" in retained.retained_fields
        and "native_open_interest" not in retained.retained_fields
    )
    current = current_futures(futures_snapshots([retained]))[0]
    assert current.open_interest_quote is None and current.native_open_interest == 2
    assert expire_retained_fields([retained], as_of=NOW + timedelta(hours=2), max_age_seconds=3600)
    assert retained.open_interest_quote is None and retained.native_open_interest == 2


def test_legacy_read_projection_is_copy_only_preserves_other_usd_venues_and_clocks():
    payload = dashboard(normalize())
    legacy = payload["futures"]["rows"][0]
    legacy.update(
        input_contract_version=None,
        open_interest_usd="100000000",
        volume_24h_usd="100",
        open_interest_quote=None,
    )
    payload["futures"]["rows"].append(
        {
            "exchange": "deribit",
            "instrument": "BTC-PERPETUAL",
            "timestamp": NOW.isoformat(),
            "normalization_version": "futures-oi.v2",
            "open_interest_usd": "200",
        }
    )
    before = deepcopy(payload)
    projected, changed = project_cached_quote(payload)
    assert changed and payload == before
    assert projected["generated_at"] == payload["generated_at"]
    row = projected["futures"]["rows"][0]
    assert (
        row["mark_price"] == legacy["mark_price"]
        and row["retained_fields"]["mark_price"] == legacy["field_timestamps"]["mark_price"]
    )
    assert row["native_open_interest"] is None and row["open_interest_usd"] is None
    assert projected["futures"]["metrics"]["aggregate_oi_usd"] == Decimal("200")
    assert projected["futures"]["metrics"]["price_oi_regime"]["state"] == "data_insufficient"
    assert project_cached_quote(projected) == (projected, True)
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live",
        data_timestamp=NOW,
        perps=[
            normalize().model_copy(
                update={"input_contract_version": None, "open_interest_usd": Decimal("100")}
            )
        ],
    )
    original = envelope.model_dump(mode="json")
    quarantine_snapshot_oi(envelope)
    assert (
        envelope.perps[0].open_interest_usd is None
        and LEGACY_QUOTE_REASON in envelope.missing_reasons
    )
    assert original["perps"][0]["open_interest_usd"] == "100"


def test_usdt_cannot_enter_usd_aggregate_or_borrow_usd_basis_reference():
    row = futures_snapshots([normalize()])[0]
    rogue = FuturesSnapshot(
        exchange="binance_futures",
        instrument="BTCUSDT",
        timestamp=NOW.isoformat(),
        quote_currency="USDT",
        open_interest_usd=Decimal("100000000"),
    )
    usd = FuturesSnapshot(
        exchange="deribit",
        instrument="BTC-PERPETUAL",
        timestamp=NOW.isoformat(),
        open_interest_usd=Decimal("20"),
    )
    assert futures_metrics([rogue, usd], price_change_pct=None)["aggregate_oi_usd"] == 20
    from dataclasses import replace

    output, _ = futures_read_rows(
        [replace(row, index_price=None)], as_of=NOW.date(), spot_price=Decimal("10")
    )
    assert output[0]["basis_pct"] is None


def test_quote_fields_documented_as_exact_native_amounts():
    schema = FuturesRow.model_json_schema()["properties"]
    for field in ("open_interest_quote", "volume_24h_quote"):
        assert "separate from USD" in schema[field]["description"]


@pytest.mark.parametrize("current", [True, False])
async def test_published_quote_read_never_fetches_or_rewrites_but_tracks_legacy_refresh(
    monkeypatch, current
):
    from app.services.btc_derivatives import live_service

    payload = dashboard(normalize())
    # This case isolates quote recovery with the current source-clock contract.
    payload["data_clock_version"] = "btc-source-clock.v1"
    # Move the fixed wire fixture as a whole, preserving its time relationships.
    # Future-clock rejection is covered by the dedicated snapshot-clock cases.
    shift = datetime.now(timezone.utc) - NOW

    def shifted(value):
        return (datetime.fromisoformat(value.replace("Z", "+00:00")) + shift).isoformat()

    payload["data_timestamp"] = shifted(payload["data_timestamp"])
    for row in payload["futures"]["rows"]:
        row["timestamp"] = shifted(row["timestamp"])
        row["field_timestamps"] = {
            key: shifted(value) for key, value in row["field_timestamps"].items()
        }
        if row.get("funding_settlement_at"):
            row["funding_settlement_at"] = shifted(row["funding_settlement_at"])
    if not current:
        payload["futures"]["rows"][0].update(input_contract_version=None, open_interest_usd="123")
    before = deepcopy(payload)

    @asynccontextmanager
    async def session():
        yield object()

    repo = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=payload))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repo)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "fresh")
    collector = SimpleNamespace(snapshot=AsyncMock(side_effect=AssertionError("no GET fetch")))
    service = live_service.BtcDerivativesLiveService(collector=collector)
    service.enqueue_refresh = Mock()
    view = await service.dashboard()
    assert view.cache_state == ("fresh" if current else "stale")
    assert service.enqueue_refresh.call_count == (0 if current else 1)
    assert view.futures.rows[0].open_interest_usd is None and payload == before
    collector.snapshot.assert_not_awaited()


@pytest.mark.parametrize("valid", [True, False])
def test_quote_quarantine_preserves_only_independently_verified_price_oi_window(valid):
    from app.schemas.btc_price_oi import PerpPriceOiWindow
    from app.services.btc_derivatives.price_oi_pairing import SOURCES

    payload = dashboard(normalize())
    payload["futures"]["rows"][0]["input_contract_version"] = None
    window = PerpPriceOiWindow(
        provider="binance_futures",
        oi_field="sumOpenInterest",
        start_at=NOW - timedelta(days=1),
        end_at=NOW,
        price_start="79000",
        price_end="80000",
        oi_start="100",
        oi_end="110",
        source_urls=SOURCES["binance_futures"],
    ).model_dump(mode="json")
    if not valid:
        window["price_change_pct"] = "99"
    payload["futures"]["price_oi"] = window
    result, changed = project_cached_quote(payload)
    assert changed
    assert result["futures"]["price_oi"] == (window if valid else None)
    assert result["futures"]["metrics"]["price_oi_regime"]["state"] == "data_insufficient"
    assert "price_up_oi_up" not in result["joint_analysis"]["evidence_groups"]["futures"]["signals"]
