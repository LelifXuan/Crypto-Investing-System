"""Native BTC/USD reference, clocks, money units and immutable legacy recovery."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.schemas.btc_derivatives import FuturesRow
from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_basis_projection import (
    LEGACY_BASIS_REASON,
    project_cached_basis,
    quarantine_deribit_snapshot,
)
from app.services.btc_derivatives.contract_oi_history import native_point
from app.services.btc_derivatives.deribit_basis import verified_deribit_basis
from app.services.btc_derivatives.futures_oi import deribit_oi_unit
from app.services.btc_derivatives.futures_read_model import futures_read_rows, futures_snapshots
from app.services.btc_derivatives.market_state_engine import build_market_state
from app.services.btc_derivatives.native_oi_inputs import collect_native_oi
from app.services.btc_derivatives.sources.adapters import AdapterResult, PublicProviderAdapter
from app.services.btc_derivatives.sources.deribit_inputs import deribit_futures
from app.services.btc_derivatives.sources.perpetual_retention import (
    expire_retained_fields,
    retain_perpetuals,
)
from app.services.btc_derivatives.sources.registry import PROVIDER_REGISTRY

NOW = datetime(2026, 10, 30, 0, 0, tzinfo=timezone.utc)
TS = int(NOW.timestamp() * 1000)


def inputs():
    book = {
        "jsonrpc": "2.0",
        "testnet": False,
        "usOut": TS * 1000,
        "result": [
            {
                "instrument_name": name,
                "base_currency": "BTC",
                "quote_currency": "USD",
                "creation_timestamp": TS,
                "mark_price": "80400.123456789",
                "open_interest": "12345678.123456789123456789",
                "volume_usd": "123456789.123456789",
                "funding_8h": "0.000000025",
                "estimated_delivery_price": "1",
            }
            for name in ("BTC-PERPETUAL", "BTC-27NOV26")
        ],
    }
    return {
        "future_book": book,
        "btc_index": {
            "jsonrpc": "2.0",
            "testnet": False,
            "usOut": TS * 1000 + 100000,
            "result": {"index_price": "80000.123456789", "estimated_delivery_price": "2"},
        },
    }


def normalized(raw=None, *, received=None):
    return deribit_futures(
        inputs() if raw is None else raw,
        received_at={"future_book": NOW, "btc_index": NOW + timedelta(milliseconds=100)}
        if received is None
        else received,
    )


def test_native_index_not_delivery_or_option_underlying_and_exact_usd_amount():
    raw = inputs()
    before = deepcopy(raw)
    rows = normalized(raw)
    assert len(rows) == 2 and raw == before
    for row in rows:
        assert row.open_interest_usd == Decimal("12345678.123456789123456789")
        assert row.open_interest_quote is None and row.quote_currency == row.oi_currency == "USD"
        assert row.index_price == Decimal("80000.123456789")
        assert row.basis_pct == pytest.approx(400 / 80000.123456789)
        assert row.collected_at == row.provider_timestamp == NOW
        assert row.field_clock_basis["index_price"] == "received"
        assert row.field_timestamps["index_price"] == NOW + timedelta(milliseconds=100)
        assert verified_deribit_basis(row)
        assert native_point(row).clock_basis == "source"
    assert rows[0].funding_period_minutes == 480
    assert rows[1].funding_rate is None and rows[1].expiry == "2026-11-27"
    output, points = futures_read_rows(futures_snapshots(rows), as_of=NOW.date(), spot_price=1)
    assert len(points) == 1 and output[1]["basis_pct"] == rows[1].basis_pct
    dto = FuturesRow.model_validate(output[1]).model_dump(mode="json")
    assert dto["index_price"] == "80000.123456789"
    assert dto["field_timestamps"]["index_price"].startswith("2026-10-30T00:00:00.100")


@pytest.mark.parametrize("bad", [None, True, "NaN", "Infinity", "0", "-1", "1e101", 80000.1])
def test_bad_index_keeps_independent_price_native_amount_and_funding(bad):
    raw = inputs()
    raw["btc_index"]["result"]["index_price"] = bad
    rows = normalized(raw)
    assert all(r.index_price is r.basis_pct is None for r in rows)
    assert all(r.mark_price is not None and r.open_interest_usd is not None for r in rows)
    assert rows[0].funding_rate == 0.000000025
    output, _ = futures_read_rows(futures_snapshots(rows), as_of=NOW.date(), spot_price=1)
    assert all(r["basis_pct"] is None for r in output)


@pytest.mark.parametrize(
    "change",
    [
        "error",
        "testnet",
        "identity",
        "wrong_shape",
        "clock_old",
        "clock_future",
        "fractional_clock",
    ],
)
def test_index_business_identity_and_server_response_checks_are_independent(change):
    raw = inputs()
    index = raw["btc_index"]
    if change == "error":
        index["error"] = {"code": 10000}
    elif change == "testnet":
        index["testnet"] = True
    elif change == "identity":
        index["result"]["index_name"] = "eth_usd"
    elif change == "wrong_shape":
        index["result"] = []
    elif change == "clock_old":
        index["usOut"] -= 121000000
    elif change == "clock_future":
        index["usOut"] += 31000000
    else:
        index["usOut"] = "123.5"
    assert all(r.basis_pct is None and r.native_open_interest is not None for r in normalized(raw))


@pytest.mark.parametrize("delta,paired", [(60, True), (-60, True), (61, False), (-61, False)])
def test_original_index_receipt_must_pair_with_book_clock(delta, paired):
    raw = inputs()
    raw["btc_index"].pop("usOut")
    rows = normalized(
        raw, received={"future_book": NOW, "btc_index": NOW + timedelta(seconds=delta)}
    )
    assert (rows[0].basis_pct is not None) == paired


def test_missing_or_naive_original_receipts_never_become_current_wall_time():
    assert normalized(received={}) == []
    assert normalized(received={"future_book": NOW.replace(tzinfo=None)}) == []
    rows = normalized(received={"future_book": NOW})
    assert rows[0].mark_price is not None and rows[0].index_price is None


def test_invalid_identity_date_conflict_and_one_bad_clock_do_not_clear_others():
    raw = inputs()
    dated = raw["future_book"]["result"][1]
    for symbol, quote in [
        ("BTC-31NOV26", "USD"),
        ("ETH-27NOV26", "USD"),
        ("BTC_USDC-27NOV26", "USDC"),
        ("BTC-27NOV26-80000-C", "USD"),
    ]:
        raw["future_book"]["result"].append(
            {**dated, "instrument_name": symbol, "quote_currency": quote}
        )
    raw["future_book"]["result"].append({**dated, "mark_price": "90000"})
    rows = normalized(raw)
    assert len(rows) == 2 and rows[0].mark_price is not None and rows[1].mark_price is None
    raw = inputs()
    raw["future_book"]["result"][1]["creation_timestamp"] = TS - 121000
    rows = normalized(raw)
    assert rows[0].basis_pct is not None and rows[1].mark_price is None


def test_linear_quote_mismatch_and_impossible_expiry_cannot_establish_native_unit():
    assert deribit_oi_unit("BTC_USDC-27NOV26", "BTC", "USDT") is None
    assert deribit_oi_unit("BTC-31NOV26", "BTC", "USD") is None
    assert deribit_oi_unit("BTC_USDC-27NOV26", "BTC", "USDC") == "BTC"


@pytest.mark.parametrize(
    "field,value", [("base_currency", []), ("quote_currency", {}), ("quote_currency", True)]
)
def test_malformed_currency_metadata_does_not_abort_other_contracts(field, value):
    raw = inputs()
    raw["future_book"]["result"][1][field] = value
    rows = normalized(raw)
    assert len(rows) == 1 and rows[0].instrument == "BTC-PERPETUAL"


def test_missing_mark_preserves_real_zero_oi_and_the_valid_standalone_index():
    raw = inputs()
    raw["future_book"]["result"][0].update(mark_price=None, open_interest="0", funding_8h="0")
    row = normalized(raw)[0]
    assert row.native_open_interest == row.open_interest_usd == row.funding_rate == 0
    assert row.mark_price is row.basis_pct is None and row.index_price is not None
    output, _ = futures_read_rows(futures_snapshots([row]), as_of=NOW.date())
    assert output[0]["index_price"] == row.index_price and native_point(row).value == 0


def test_retained_basis_is_original_tuple_not_new_mark_times_old_index():
    old = normalized()[1]
    raw = inputs()
    raw.pop("btc_index")
    raw["future_book"].pop("usOut")
    raw["future_book"]["result"][1].update(mark_price="90000", creation_timestamp=TS + 300000)
    new = normalized(raw, received={"future_book": NOW + timedelta(minutes=5)})[1]
    kept = retain_perpetuals([new], [old], as_of=new.collected_at, max_age_seconds=7200)[0]
    assert kept.mark_price == 90000 and kept.basis_pct == old.basis_pct
    assert kept.basis_pct != pytest.approx(
        float((kept.mark_price - kept.index_price) / kept.index_price)
    )
    assert verified_deribit_basis(kept)
    output, points = futures_read_rows(futures_snapshots([kept]), as_of=NOW.date())
    assert not points and output[0]["retained_fields"]["basis_pct"] == NOW
    assert output[0]["field_timestamps"]["index_price"] == old.field_timestamps["index_price"]
    assert "mark_price" not in kept.retained_fields
    expire_retained_fields([kept], as_of=NOW + timedelta(hours=3), max_age_seconds=7200)
    assert kept.basis_pct is kept.index_price is None and kept.mark_price == 90000


def test_complete_book_failure_restores_basis_identity_and_original_clocks():
    old = normalized()[0]
    result = AdapterResult(provider="deribit")
    PublicProviderAdapter(PROVIDER_REGISTRY["deribit"], None, None)._normalize(
        {}, result, received_at={}
    )
    kept = retain_perpetuals(
        result.perps, [old], as_of=NOW + timedelta(minutes=1), max_age_seconds=7200
    )[0]
    assert verified_deribit_basis(kept) and kept.basis_pct == old.basis_pct
    assert kept.field_timestamps["basis_pct"] == NOW and "basis_pct" in kept.retained_fields


def cached_payload():
    row = normalized()[1].model_dump(mode="json")
    row.update(
        exchange="deribit",
        timestamp=NOW.isoformat(),
        input_contract_version=None,
        basis_pct=0.9,
        annualized_basis_pct=1.2,
    )
    return {
        "snapshot_state": "live",
        "generated_at": NOW.isoformat(),
        "data_timestamp": NOW.isoformat(),
        "joint_analysis": build_market_state(
            price_oi_state="price_up_oi_up",
            funding_state="neutral",
            basis_state="basis_rising",
            iv_state="iv_neutral",
            skew_state="skew_neutral",
            wall_movement={},
            max_pain_movement="stable",
            data_quality_status="live",
        ),
        "futures": {
            "rows": [row],
            "metrics": {"aggregate_oi_usd": "12345678.123456789123456789"},
            "charts": {
                "term_structure": {
                    "id": "term_structure",
                    "title": "期限结构",
                    "labels": ["2026-11-27"],
                    "status": "ok",
                    "datasets": [
                        {"label": "ATM IV", "data": [0.3]},
                        {"label": "Basis", "data": [0.9]},
                        {"label": "年化 Basis", "data": [1.2]},
                    ],
                }
            },
        },
        "options": {"unchanged": True},
    }


def test_published_legacy_projection_withdraws_only_bad_basis_without_mutation():
    raw = cached_payload()
    before = deepcopy(raw)
    view, changed = project_cached_basis(raw)
    assert changed and raw == before
    row = view["futures"]["rows"][0]
    assert row["basis_pct"] is row["annualized_basis_pct"] is row["index_price"] is None
    assert row["open_interest_usd"] == raw["futures"]["rows"][0]["open_interest_usd"]
    assert view["options"] == raw["options"] and view["data_timestamp"] == raw["data_timestamp"]
    assert view["futures"]["charts"]["term_structure"]["datasets"] == [
        {"label": "ATM IV", "data": [0.3]},
        {"label": "Basis", "data": [None]},
        {"label": "年化 Basis", "data": [None]},
    ]
    signals = view["joint_analysis"]["evidence_groups"]["futures"]["signals"]
    assert "basis_rising" not in signals and "price_up_oi_up" in signals
    assert project_cached_basis(view) == (view, True)


def test_legacy_linear_wrong_usd_amount_cannot_survive_in_cached_aggregate():
    raw = cached_payload()
    row = raw["futures"]["rows"][0]
    row.update(
        instrument="BTC_USDC-27NOV26",
        quote_currency=None,
        oi_currency=None,
        native_oi_unit="BTC",
        open_interest_usd="999999999",
        native_open_interest="1.25",
    )
    view, _ = project_cached_basis(raw)
    assert view["futures"]["rows"][0]["open_interest_usd"] is None
    assert view["futures"]["rows"][0]["quote_currency"] == "USDC"
    assert view["futures"]["metrics"]["aggregate_oi_usd"] is None
    assert view["futures"]["metrics"]["price_oi_regime"]["state"] == "data_insufficient"


@pytest.mark.parametrize("symbol", ["BTC-31NOV26", "ETH-27NOV26", "BTC_USDC-31NOV26"])
def test_invalid_cached_product_cannot_keep_btc_usd_money_or_direction(symbol):
    raw = cached_payload()
    raw["futures"]["rows"][0]["instrument"] = symbol
    view, _ = project_cached_basis(raw)
    row = view["futures"]["rows"][0]
    assert row["open_interest_usd"] is row["mark_price"] is row["native_open_interest"] is None
    assert view["futures"]["metrics"]["aggregate_oi_usd"] is None


def test_normalized_legacy_cache_keeps_valid_usd_amount_but_requests_index_refresh():
    row = normalized()[0]
    row.input_contract_version = None
    original = row.model_dump(mode="json")
    envelope = LiveSnapshotEnvelope(snapshot_state="live", perps=[row], data_timestamp=NOW)
    quarantine_deribit_snapshot(envelope)
    assert row.model_dump(mode="json") == original
    assert envelope.perps[0].open_interest_usd == row.open_interest_usd
    assert envelope.perps[0].basis_pct is envelope.perps[0].index_price is None
    assert LEGACY_BASIS_REASON in envelope.missing_reasons


@pytest.mark.asyncio
async def test_native_oi_sampler_keeps_its_minimal_existing_request_plan():
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY["deribit"], None, None)

    async def fetch(endpoint, **_):
        assert endpoint.name == "future_book"
        return inputs()["future_book"], 1, None, NOW

    adapter._fetch = AsyncMock(side_effect=fetch)
    rows, errors = await collect_native_oi(adapter)
    assert not errors and len(rows) == 2
    adapter._fetch.assert_awaited_once()
    assert all(native_point(row) is not None for row in rows)


@pytest.mark.asyncio
async def test_published_legacy_read_enqueues_existing_refresh_without_fetch_or_rewrite(
    monkeypatch,
):
    from app.services.btc_derivatives import live_service

    raw = cached_payload()
    raw["futures"]["metrics"].update(
        oi_contract_version="futures-oi.v2", funding_contract_version="funding-period.v1"
    )
    before = deepcopy(raw)

    @asynccontextmanager
    async def session():
        yield object()

    repository = SimpleNamespace(
        get_page_snapshot_cache=AsyncMock(return_value=SimpleNamespace(payload_json=raw))
    )
    monkeypatch.setattr(live_service.db_manager, "session", session)
    monkeypatch.setattr(live_service, "MarketRepository", lambda _: repository)
    monkeypatch.setattr(live_service, "cache_status", lambda _: "fresh")
    collector = SimpleNamespace(
        snapshot=AsyncMock(side_effect=AssertionError("GET must not fetch"))
    )
    service = live_service.BtcDerivativesLiveService(collector=collector)
    service.enqueue_refresh = Mock()
    result = await service.dashboard()
    assert result.cache_state == "stale" and result.futures.rows[0].basis_pct is None
    assert result.futures.rows[0].open_interest_usd == Decimal("12345678.123456789123456789")
    service.enqueue_refresh.assert_called_once()
    collector.snapshot.assert_not_awaited()
    assert raw == before


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["valid", "error", "testnet", "shape", "null"])
async def test_index_fetch_validates_fixed_request_and_business_response_before_cache(
    tmp_path, monkeypatch, kind
):
    import httpx

    from app.services.btc_derivatives.sources import http
    from app.services.btc_derivatives.sources.backoff import SourceBackoff
    from app.services.btc_derivatives.sources.cache import LiveSourceCache
    from app.services.btc_derivatives.sources.http import SourceHttpClient

    body = inputs()["btc_index"]
    if kind == "error":
        body["error"] = {"code": 10000, "message": "verification failure"}
    elif kind == "testnet":
        body["testnet"] = True
    elif kind == "shape":
        body["result"] = []
    elif kind == "null":
        body["result"]["index_price"] = None

    def handler(request):
        assert request.url.path == "/api/v2/public/get_index_price"
        assert dict(request.url.params) == {"index_name": "btc_usd"}
        return httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(
        http,
        "client_for_source",
        lambda *_, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw),
    )
    cache = LiveSourceCache(tmp_path / "cache")
    adapter = PublicProviderAdapter(
        PROVIDER_REGISTRY["deribit"],
        SourceHttpClient(backoff=SourceBackoff(tmp_path / "guard.json")),
        cache,
    )
    endpoint = next(e for e in adapter.spec.endpoints if e.name == "btc_index")
    result, _, error, receipt = await adapter._fetch(endpoint, force=True)
    if kind == "valid":
        assert result == body and error is None and receipt is not None
        assert cache.read_raw("deribit", "btc_index", 60) == body
    else:
        assert error is not None and result is receipt is None
        assert cache.read_raw("deribit", "btc_index", 60) is None


@pytest.mark.asyncio
async def test_all_http_success_with_one_dated_gap_is_still_partial():
    raw = inputs()
    raw["future_book"]["result"][1]["mark_price"] = None
    adapter = PublicProviderAdapter(PROVIDER_REGISTRY["deribit"], None, None)

    async def fetch(endpoint, **_):
        return raw.get(endpoint.name, {"result": []}), 1, None, NOW

    adapter._fetch = AsyncMock(side_effect=fetch)
    result = await adapter.collect()
    assert result.endpoint_success == result.endpoint_total
    assert result.perps[0].mark_price is not None
    assert "BTC-27NOV26.mark_price" in result.missing_fields
