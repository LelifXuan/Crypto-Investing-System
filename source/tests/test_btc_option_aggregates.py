"""Missing totals must not manufacture concentration or directional confirmation."""

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_btc_derivatives_wall_max_pain import _quotes
from test_btc_max_pain_coverage import EXPIRY, NOW, source_options

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_option_aggregates import project_cached_option_aggregates
from app.services.btc_derivatives.option_aggregates import (
    AGGREGATE_VERSION,
    aggregate_movement,
    option_aggregates,
    ratio,
    verified_aggregate_history,
)
from app.services.btc_derivatives.options_metrics import chain_rows_for_expiry
from app.services.btc_derivatives.service import BtcDerivativesService
from app.services.strategy_unified.direction_resolution import derivatives_subsignals_from_features


def aggregate(quotes):
    return option_aggregates(chain_rows_for_expiry(quotes, quotes[0].expiry), source_quotes=quotes)


@pytest.mark.parametrize("field", ["open_interest", "volume_24h"])
@pytest.mark.parametrize("index", range(6))
@pytest.mark.parametrize("value", [None, True, -1, "NaN"])
def test_missing_metric_invalidates_only_its_own_side_and_ratio(field, index, value):
    quotes = _quotes()
    baseline = aggregate(quotes)
    quotes[index] = replace(quotes[index], **{field: value})
    result = aggregate(quotes)
    side = quotes[index].option_type
    prefix = "oi" if field == "open_interest" else "volume"
    total_key = f"{side}_oi" if field == "open_interest" else f"{side}_volume_24h"
    assert result["ratios"][total_key] is None
    assert result["ratios"][f"put_call_{prefix}_ratio"] is None
    other = "volume" if prefix == "oi" else "oi"
    assert (
        result["ratios"][f"put_call_{other}_ratio"] == baseline["ratios"][f"put_call_{other}_ratio"]
    )
    if field == "open_interest":
        assert result["walls"][f"{side}_wall_strike"] is None
        opposite = "put" if side == "call" else "call"
        assert (
            result["walls"][f"{opposite}_wall_strike"]
            == baseline["walls"][f"{opposite}_wall_strike"]
        )
    else:
        for name in (
            "call_wall_strike",
            "put_wall_strike",
            "call_wall_concentration",
            "put_wall_concentration",
        ):
            assert result["walls"][name] == baseline["walls"][name]


def test_complete_inputs_retain_exact_totals_shares_and_original_ratio_bands():
    result = aggregate(_quotes())
    assert result["ratios"]["call_oi"] == Decimal(100)
    assert result["ratios"]["put_oi"] == Decimal(80)
    assert result["ratios"]["total_oi"] == Decimal(180)
    assert result["ratios"]["put_call_oi_ratio"] == 0.8
    assert result["ratios"]["put_call_volume_ratio"] == 32 / 45
    assert result["walls"]["call_wall_strike"] == 110
    assert result["walls"]["call_wall_concentration"] == 0.6
    assert result["walls"]["put_wall_concentration"] == 0.625


def test_partial_call_denominator_does_not_flip_strategy_confirmation_from_long_to_short():
    quotes = [replace(quote, provider="deribit") for quote in _quotes()]
    complete = aggregate(quotes)["ratios"]
    quotes[4] = replace(quotes[4], open_interest=None)
    partial = aggregate(quotes)["ratios"]

    def confirmations(ratios):
        return [
            s.direction
            for s in derivatives_subsignals_from_features(
                {"put_call_ratios": ratios}, instrument_id="btc-usdt-perp", asset_scope="own_asset"
            )
            if s.indicator_key == "put_call_oi_ratio"
        ]

    assert confirmations(complete) == ["LONG"]
    # Old 80 / (100-60) cannot re-enter the shadow resolver without source proof.
    assert confirmations({"put_call_oi_ratio": 2.0}) == []
    assert confirmations(partial) == []


def test_true_zero_numerator_is_not_missing_and_zero_denominator_is_not_infinity():
    quotes = _quotes()
    puts_zero = [replace(q, open_interest=0) if q.option_type == "put" else q for q in quotes]
    result = aggregate(puts_zero)
    assert result["ratios"]["put_call_oi_ratio"] == 0 and result["ratios"]["put_oi"] == 0
    assert result["walls"]["put_wall_strike"] is None
    calls_zero = [replace(q, open_interest=0) if q.option_type == "call" else q for q in quotes]
    assert aggregate(calls_zero)["ratios"]["put_call_oi_ratio"] is None
    assert ratio(Decimal("1e-100"), Decimal("1e300")) is None
    assert ratio(Decimal("1e300"), Decimal("1e-100")) is None


def test_duplicate_observations_do_not_double_count_and_conflicts_are_metric_specific():
    quotes = _quotes()
    before = aggregate(quotes)
    same = aggregate([*quotes, quotes[0]])
    assert same["ratios"]["total_oi"] == before["ratios"]["total_oi"]
    conflict = aggregate([*quotes, replace(quotes[0], open_interest=999)])
    assert conflict["ratios"]["put_call_oi_ratio"] is None
    assert conflict["ratios"]["put_call_volume_ratio"] == before["ratios"]["put_call_volume_ratio"]
    assert (
        conflict["ratios"]["coverage"]["open_interest"]["call"]["reason"] == "conflicting_duplicate"
    )


@pytest.mark.parametrize("change", [{"provider": "okx"}, {"expiry": "2027-01-29"}])
def test_mixed_scope_does_not_form_a_denominator(change):
    quotes = [replace(q, provider="deribit") for q in _quotes()]
    quotes[0] = replace(quotes[0], **change)
    result = aggregate(quotes)
    assert result["ratios"]["total_oi"] is result["ratios"]["put_call_oi_ratio"] is None


def test_absent_side_is_not_an_observed_zero():
    result = aggregate([q for q in _quotes() if q.option_type == "call"])
    assert result["ratios"]["put_oi"] is result["ratios"]["put_call_oi_ratio"] is None
    assert result["walls"]["call_wall_strike"] == 110
    assert result["ratios"]["coverage"]["open_interest"]["put"]["reason"] == "absent_side"


def point(day, *, version=AGGREGATE_VERSION, coverage=None):
    return {
        "timestamp": (NOW - timedelta(days=day)).isoformat(),
        "source_provider": "deribit",
        "source_expiry": EXPIRY,
        "option_aggregate_contract_version": version,
        "option_aggregate_coverage": coverage or aggregate(_quotes())["ratios"]["coverage"],
        "call_wall_strike": 90000,
        "put_wall_strike": 70000,
        "put_call_oi_ratio": 0.8,
        "put_call_volume_ratio": 32 / 45,
        "max_pain_strike": 80000,
        "spot_price": 81000,
    }


def dashboard(missing_field=None, history=()):
    rows = source_options()
    for row in rows:
        row.volume_24h = Decimal(5 if row.option_type == "call" else 10)
    if missing_field:
        setattr(rows[0], missing_field, None)
    return BtcDerivativesService().build_dashboard(
        live_snapshot=LiveSnapshotEnvelope(
            snapshot_state="live",
            options=rows,
            data_timestamp=NOW,
            primary_option_provider="deribit",
            key_level_history=list(history),
        ),
        expiry_mode="fixed",
        expiry=EXPIRY,
    )


def test_cross_term_share_does_not_renormalize_around_a_missing_expiry_total():
    baseline = dashboard()
    result = dashboard("open_interest")
    ladder = result.options.maturity_ladder
    assert [r["term_oi_share"] for r in baseline.options.maturity_ladder] == [0.5, 0.5]
    assert [r["total_oi"] for r in ladder] == [None, Decimal(200)]
    assert all(r["term_oi_share"] is None for r in ladder)
    assert ladder[0]["call_wall"] is None and ladder[0]["put_wall"] == 80000
    assert ladder[1]["call_wall"] == 80000 and ladder[1]["put_wall"] == 80000
    assert result.options.metrics["put_call_ratios"]["put_call_oi_ratio"] is None
    assert result.options.metrics["put_call_ratios"]["put_call_volume_ratio"] == 2
    assert result.hedge_context == baseline.hedge_context
    assert result.options.metrics["skew_25d"] == baseline.options.metrics["skew_25d"]


def test_volume_gap_does_not_withdraw_oi_totals_peaks_or_term_shares():
    baseline = dashboard()
    result = dashboard("volume_24h")
    assert result.options.walls == baseline.options.walls | {
        "coverage": result.options.walls["coverage"]
    }
    assert result.options.metrics["put_call_ratios"]["put_call_oi_ratio"] == 1
    assert result.options.metrics["put_call_ratios"]["put_call_volume_ratio"] is None
    assert [r["term_oi_share"] for r in result.options.maturity_ladder] == [0.5, 0.5]
    assert result.options.max_pain == baseline.options.max_pain


def test_history_preserves_each_independent_metric_and_original_records():
    quotes = _quotes()
    quotes[4] = replace(quotes[4], open_interest=None)
    points = [point(2, version=None), point(1, coverage=aggregate(quotes)["ratios"]["coverage"])]
    original = deepcopy(points)
    view = verified_aggregate_history(points)
    assert points == original
    assert view[0]["call_wall_strike"] is view[0]["put_call_oi_ratio"] is None
    assert view[1]["call_wall_strike"] is view[1]["put_call_oi_ratio"] is None
    assert view[1]["put_wall_strike"] == 70000 and view[1]["put_call_volume_ratio"] == 32 / 45
    assert all(p["max_pain_strike"] == 80000 and p["spot_price"] == 81000 for p in view)
    assert (
        aggregate_movement(
            view, "call_wall_strike", current=90000, provider="deribit", expiry=EXPIRY
        )
        == "data_insufficient"
    )


def legacy_payload():
    payload = dashboard(history=[point(2), point(1)]).model_dump(mode="json")
    payload["options"]["walls"].pop("contract_version")
    payload["options"]["metrics"]["put_call_ratios"].pop("contract_version")
    for row in payload["options"]["maturity_ladder"]:
        row.pop("oi_aggregate_contract_version")
    for chart in payload["options"]["charts"].values():
        for item in chart.get("metadata", {}).get("points", []):
            item.pop("option_aggregate_contract_version", None)
    return payload


def test_old_cache_projection_withdraws_ratios_and_peaks_but_not_prices_or_verified_payout():
    payload = legacy_payload()
    original = deepcopy(payload)
    view, refresh = project_cached_option_aggregates(payload)
    assert refresh and payload == original and view["snapshot_state"] == "stale"
    assert view["options"]["metrics"]["put_call_ratios"]["put_call_oi_ratio"] is None
    assert view["options"]["walls"]["call_wall_strike"] is None
    for field in ("chain", "max_pain"):
        assert view["options"][field] == original["options"][field]
    assert (
        view["futures"] == original["futures"]
        and view["hedge_context"] == original["hedge_context"]
    )
    assert (
        view["data_timestamp"] == original["data_timestamp"]
        and view["generated_at"] == original["generated_at"]
    )
    assert project_cached_option_aggregates(view) == (view, False)


def test_current_cache_passes_through_and_history_only_repair_does_not_request_refresh():
    payload = dashboard().model_dump(mode="json")
    view, refresh = project_cached_option_aggregates(payload)
    assert view is payload and not refresh
    payload = {
        "options": {
            "charts": {
                "options_risk_premium_history": {
                    "datasets": [{"label": "Put/Call OI", "data": [0.8]}],
                    "metadata": {"points": [point(1, version=None)]},
                }
            }
        }
    }
    view, refresh = project_cached_option_aggregates(payload)
    assert not refresh
    assert view["options"]["charts"]["options_risk_premium_history"]["datasets"][0]["data"] == [
        None
    ]
    assert "joint_analysis" not in view


@pytest.mark.asyncio
async def test_published_get_only_projects_a_copy_and_enqueues_existing_refresh(monkeypatch):
    from app.services.btc_derivatives import live_service

    payload = legacy_payload()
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
    for name in (
        "oi",
        "funding",
        "history",
        "quote",
        "basis",
        "clock",
        "skew",
        "iv",
        "protection",
        "option_currency",
        "option_price",
        "option_quantity",
    ):
        monkeypatch.setattr(live_service, f"project_cached_{name}", lambda value: (value, False))
    collector = SimpleNamespace(snapshot=AsyncMock(side_effect=AssertionError("GET fetched")))
    service = live_service.BtcDerivativesLiveService(collector=collector)
    service.enqueue_refresh = Mock()
    result = await service.dashboard()
    assert payload == original and result.cache_state == "stale"
    assert result.options.metrics["put_call_ratios"]["put_call_oi_ratio"] is None
    service.enqueue_refresh.assert_called_once()
    collector.snapshot.assert_not_awaited()


@pytest.mark.asyncio
async def test_publication_versions_aggregate_coverage_without_rewriting_old_archive(tmp_path):
    from app.services.btc_derivatives.archive import DerivativesArchive
    from app.services.btc_derivatives.live_service import BtcDerivativesLiveService
    from app.services.btc_derivatives.sources.cache import LiveSourceCache

    archive = DerivativesArchive(tmp_path / "archive")
    cache = LiveSourceCache(tmp_path / "cache")
    archive.append(
        provider="derived",
        underlying="BTC",
        data_type="daily_metrics",
        captured_at=NOW - timedelta(days=1),
        records=[point(1, version=None)],
    )
    original = {p: p.read_bytes() for p in (tmp_path / "archive").rglob("*.gz")}
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live",
        options=source_options(),
        data_timestamp=NOW,
        primary_option_provider="deribit",
    )
    reader = BtcDerivativesLiveService(
        collector=SimpleNamespace(
            snapshot=AsyncMock(return_value=envelope), archive=archive, cache=cache
        )
    )
    reader._publish_dashboard = AsyncMock()
    await reader.dashboard(force=True, expiry_mode="fixed", expiry=EXPIRY)
    newest = cache.read_history()[-1]
    assert newest["option_aggregate_contract_version"] == AGGREGATE_VERSION
    assert newest["option_aggregate_coverage"]["open_interest"]["call"]["status"] == "complete"
    assert all(p.read_bytes() == contents for p, contents in original.items())
