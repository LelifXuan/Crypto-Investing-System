"""History provenance cannot be borrowed from the current perpetual snapshot."""

from copy import deepcopy
from datetime import timedelta

from test_btc_derivatives_chart_consolidation import _inputs
from test_btc_history_inputs import AS_OF, START, inputs

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope, NormalizedPerpSnapshot
from app.services.btc_derivatives.archive import NATIVE_HISTORY_TYPE
from app.services.btc_derivatives.chart_builder import build_consolidated_dashboard_charts
from app.services.btc_derivatives.history_read_model import (
    HISTORY_VIEW_VERSION,
    history_rows,
    project_cached_history,
)
from app.services.btc_derivatives.live_service import _empty_dashboard
from app.services.btc_derivatives.sources.adapters import AdapterResult
from app.services.btc_derivatives.sources.cache import LiveSourceCache
from app.services.btc_derivatives.sources.collector import LiveCollector
from app.services.btc_derivatives.sources.history_inputs import normalize_binance_history


def normalized():
    return normalize_binance_history(inputs(), as_of=AS_OF)


def test_legacy_funding_is_not_promoted_but_other_original_readings_survive():
    old = [
        {
            "timestamp": "2026-09-05",
            "spot_price": "80000",
            "aggregate_oi_usd": "100",
            "funding_rate": 0,
            "funding_zscore": 12,
        }
    ]
    before = deepcopy(old)
    view = history_rows(old)
    assert view[0]["funding_rate"] is None and view[0]["funding_zscore"] is None
    assert view[0]["spot_price"] == "80000" and view[0]["aggregate_oi_usd"] == "100"
    assert old == before


def test_builder_uses_historical_identity_units_and_independent_clocks():
    rows = normalized()
    original = deepcopy(rows)
    data = _inputs() | {"price_history": rows, "futures_rows": [{"exchange": "bybit"}]}
    chart = build_consolidated_dashboard_charts(**data)["charts"]["leverage_pressure_timeline"]
    assert chart["metadata"]["providers"] == ["binance_futures"]
    assert chart["metadata"]["history_contract"]["version"] == HISTORY_VIEW_VERSION
    assert chart["metadata"]["history_contract"]["bucket_precision"] == "date"
    assert chart["metadata"]["source_caption"] == "Binance · BTC USDT 永续"
    assert [d["display_label"] for d in chart["datasets"]] == [
        "BTC 标记价",
        "Binance OI",
        "日均结算费率 Z",
        "日均结算费率",
    ]
    assert chart["datasets"][0]["unit"] == "USDT" and chart["datasets"][1]["unit"] == "USDT"
    index = chart["labels"].index("2026-09-05")
    assert chart["datasets"][0]["observed_at"][index] == "2026-09-05T23:59:59.999000+00:00"
    assert chart["datasets"][1]["observed_at"][index] == "2026-09-06T00:00:00+00:00"
    assert chart["datasets"][2]["observed_at"][index] is None
    assert chart["metadata"]["updated_at"] == AS_OF.isoformat()
    assert rows == original


def test_no_option_chain_path_keeps_history_provider_instead_of_current_perps():
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live",
        data_timestamp=AS_OF,
        perps=[
            NormalizedPerpSnapshot(
                provider="deribit",
                instrument="BTC-PERPETUAL",
                mark_price="80000",
                collected_at=AS_OF,
                provider_timestamp=AS_OF,
            )
        ],
        price_history=normalized(),
    )
    result = _empty_dashboard(
        envelope, expiry_mode="fixed", maturity_bucket="60D", window=None, strike_range_pct="30"
    )
    chart = result.futures.charts["leverage_pressure_timeline"]
    assert chart.metadata["providers"] == ["binance_futures"]
    assert chart.metadata["updated_at"] == AS_OF.isoformat()
    assert chart.metadata["data_points"] == len(envelope.price_history)


def test_cached_projection_keeps_prices_but_withdraws_unverified_z_and_attribution():
    chart = {
        "status": "ok",
        "datasets": [
            {"label": "BTC 价格", "data": [80000]},
            {"label": "聚合 OI", "data": [100]},
            {"label": "Funding Z", "data": [10]},
        ],
        "metadata": {
            "providers": ["okx"],
            "primary_provider": "okx",
            "updated_at": AS_OF.isoformat(),
        },
    }
    payload = {
        "snapshot_state": "live",
        "futures": {"charts": {"leverage_pressure_timeline": chart}},
    }
    before = deepcopy(payload)
    view, changed = project_cached_history(payload)
    projected = view["futures"]["charts"]["leverage_pressure_timeline"]
    assert changed and view["snapshot_state"] == "stale"
    assert [d["data"] for d in projected["datasets"]] == [[80000], [100], [None]]
    assert projected["metadata"]["providers"] == [] and projected["metadata"]["updated_at"] is None
    assert payload == before
    assert project_cached_history(view) == (view, False)


def test_old_z_only_chart_is_an_explicit_gap_instead_of_a_blank_live_canvas():
    payload = {
        "futures": {
            "charts": {
                "leverage_pressure_timeline": {"datasets": [{"label": "Funding Z", "data": [3]}]}
            }
        }
    }
    view, _ = project_cached_history(payload)
    assert view["futures"]["charts"]["leverage_pressure_timeline"]["status"] == "data_insufficient"


def test_corrupt_funding_basis_is_local_to_funding_not_price_or_interest():
    row = normalized()[-1]
    row["funding_basis"] = ["corrupt"]
    view = history_rows([row])[0]
    assert view["funding_zscore"] is None
    assert (
        view["spot_price"] == row["spot_price"]
        and view["aggregate_oi_usd"] == row["aggregate_oi_usd"]
    )


def test_replay_baseline_contains_only_native_settlements_from_previous_calendar_days():
    row = next(r for r in normalized() if r["timestamp"] == "2026-09-05")
    basis = row["funding_basis"]["baseline"]
    assert len(basis["inputs"]) == 30
    assert basis["inputs"][0]["day"] == (START + timedelta(days=5)).date().isoformat()
    assert all(len(item["observations"]) == 3 for item in basis["inputs"])
    assert max(item["day"] for item in basis["inputs"]) < row["timestamp"]


def test_partial_history_keeps_verified_field_in_cache_but_archives_only_new_observations(tmp_path):
    cache = LiveSourceCache(tmp_path / "cache")
    collector = LiveCollector(cache=cache)
    old = next(row for row in normalized() if row["timestamp"] == "2026-09-05")
    before = deepcopy(old)
    collector._persist_price_history([AdapterResult(provider="binance_futures", history=[old])])
    partial = deepcopy(old)
    partial["spot_price"] = None
    partial["field_timestamps"].pop("spot_price")
    merged = collector._merge_price_history([partial])
    assert merged[0]["spot_price"] == old["spot_price"]
    assert merged[0]["field_timestamps"]["spot_price"] == old["field_timestamps"]["spot_price"]
    collector._persist_price_history(
        [AdapterResult(provider="binance_futures", history=[partial])], cache_history=merged
    )
    assert cache.read_history()[0]["spot_price"] == old["spot_price"]
    archived = collector.archive.read_records(data_type="daily_metrics")
    assert any(r["spot_price"] is None for r in archived)
    assert all(not r.get("retained_history_fields") for r in archived)
    native = collector.archive.read_records(data_type=NATIVE_HISTORY_TYPE)
    assert any(r["spot_price"] is None for r in native)
    assert all(not r.get("retained_history_fields") for r in native)
    assert any(r["funding_basis"] == old["funding_basis"] for r in native)
    assert old == before
    corrected = deepcopy(old)
    corrected["spot_price"] = "82000"
    assert collector._merge_price_history([corrected])[0]["spot_price"] == "82000"


def test_legacy_history_is_not_published_as_a_verified_native_archive(tmp_path):
    collector = LiveCollector(cache=LiveSourceCache(tmp_path / "cache"))
    collector._persist_price_history(
        [AdapterResult(provider="binance_futures", history=[{"timestamp": "2026-09-05"}])]
    )
    assert collector.archive.read_records(data_type=NATIVE_HISTORY_TYPE) == []
    assert collector.archive.read_records(data_type="daily_metrics")


def test_batch_cache_matches_sequential_identity_and_writes_once(tmp_path, monkeypatch):
    rows = [
        {"timestamp": f"2026-09-{day:02}", "series_key": series, "value": day}
        for day in range(1, 26)
        for series in ("native_history", "option_levels")
    ]
    rows.append({"timestamp": "2026-09-05", "series_key": "native_history", "value": 99})
    sequential, batched = LiveSourceCache(tmp_path / "a"), LiveSourceCache(tmp_path / "b")
    for row in rows:
        expected = sequential.append_daily(row)
    writes = []
    original = batched._write

    def write(path, body):
        writes.append(path)
        original(path, body)

    monkeypatch.setattr(batched, "_write", write)
    assert batched.append_daily_many(rows) == expected
    assert writes == [batched.history_path]


def test_malformed_cache_item_does_not_discard_other_historical_rows(tmp_path):
    cache = LiveSourceCache(tmp_path / "cache")
    valid = {"timestamp": "2026-09-05", "series_key": "other", "value": "10"}
    cache._write(cache.history_path, ["broken", valid])
    cache.append_daily_many([{"timestamp": "2026-09-06", "series_key": "native", "value": "20"}])
    assert valid in cache.read_history() and len(cache.read_history()) == 2
