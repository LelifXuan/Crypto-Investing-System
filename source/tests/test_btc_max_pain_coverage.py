"""Partial OI must not become a fully specified payout or migration claim."""

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from random import Random
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_btc_derivatives_wall_max_pain import _quotes
from test_btc_option_iv import cost_dashboard, quote, set_quote_prices

from app.schemas.btc_derivatives_sources import LiveSnapshotEnvelope
from app.services.btc_derivatives.cached_max_pain import project_cached_max_pain
from app.services.btc_derivatives.max_pain import (
    MAX_PAIN_VERSION,
    max_pain,
    max_pain_movement,
    verified_max_pain_history,
)
from app.services.btc_derivatives.models import OptionQuote
from app.services.btc_derivatives.options_metrics import chain_rows_for_expiry
from app.services.btc_derivatives.service import BtcDerivativesService

NOW = datetime(2026, 10, 30, tzinfo=timezone.utc)
EXPIRY = "2026-11-27"


def calculate(quotes):
    return max_pain(chain_rows_for_expiry(quotes, quotes[0].expiry), source_quotes=quotes)


@pytest.mark.parametrize("index", range(6))
@pytest.mark.parametrize("value", [None, True, -1, "NaN", "Infinity", "bad"])
def test_one_missing_or_invalid_oi_prevents_payout_while_other_oi_remains(index, value):
    quotes = _quotes()
    quotes[index] = replace(quotes[index], open_interest=value)
    result = calculate(quotes)
    assert result["status"] == "data_insufficient" and result["reason"] == "missing_oi"
    assert result["strike"] is result["total_payout"] is None and not result["payout_curve"]
    assert result["coverage"]["missing_oi_count"] == 1


@pytest.mark.parametrize("seed", range(12))
def test_exact_sweep_matches_independent_contract_payout_at_every_strike(seed):
    random = Random(seed)
    quotes = [
        OptionQuote(
            EXPIRY,
            Decimal(50000 + 1000 * index) + Decimal("0.00000000000001"),
            side,
            provider="deribit",
            open_interest=Decimal(random.randint(0, 1000)) / 100,
        )
        for index in range(1, 31)
        for side in ("call", "put")
    ]
    result = calculate(quotes)
    with localcontext() as context:
        context.prec = 256
        expected = [
            {
                "strike": strike,
                "total_payout": sum(
                    (
                        max(
                            Decimal(0),
                            strike - q.strike if q.option_type == "call" else q.strike - strike,
                        )
                        * q.open_interest
                        for q in quotes
                    ),
                    Decimal(0),
                ),
            }
            for strike in sorted({q.strike for q in quotes})
        ]
    assert result["payout_curve"] == expected
    assert (
        result["strike"] == min(expected, key=lambda p: (p["total_payout"], p["strike"]))["strike"]
    )
    assert all(isinstance(point["total_payout"], Decimal) for point in result["payout_curve"])


def test_true_zero_is_valid_but_all_zero_does_not_create_an_arbitrary_price():
    quotes = _quotes()
    quotes[0] = replace(quotes[0], open_interest=0)
    assert calculate(quotes)["status"] == "ok"
    result = calculate([replace(q, open_interest=0) for q in quotes])
    assert result["reason"] == "zero_oi" and result["strike"] is None


def test_sweep_preserves_small_payouts_across_the_full_accepted_decimal_range():
    inputs = [
        ("1e99", "call", "1e-70"),
        ("1e-33", "call", "1e-43"),
        ("1e-20", "call", "1e-9"),
        ("1e-34", "call", "1e-8"),
        ("1e61", "call", "1e61"),
        ("1e32", "put", "1e-62"),
        ("1e-59", "put", "1e41"),
        ("1e70", "put", "1e69"),
        ("1e-30", "put", "1e-58"),
        ("1e-98", "put", "1e66"),
    ]
    quotes = [
        OptionQuote(EXPIRY, Decimal(k), side, open_interest=Decimal(oi)) for k, side, oi in inputs
    ]
    with localcontext() as context:
        context.prec = 1024
        expected = [
            {
                "strike": s,
                "total_payout": sum(
                    (
                        max(Decimal(0), s - q.strike if q.option_type == "call" else q.strike - s)
                        * q.open_interest
                        for q in quotes
                    ),
                    Decimal(0),
                ),
            }
            for s in sorted({q.strike for q in quotes})
        ]
    assert calculate(quotes)["payout_curve"] == expected


@pytest.mark.parametrize("field,value", [("provider", "okx"), ("expiry", "2027-01-29")])
def test_mixed_scope_never_sums_two_different_option_chains(field, value):
    quotes = [replace(q, provider="deribit") for q in _quotes()]
    quotes[0] = replace(quotes[0], **{field: value})
    assert calculate(quotes)["reason"] == "mixed_scope"


def test_duplicate_oi_is_deduplicated_and_conflict_survives_chain_last_row_wins():
    quotes = _quotes()
    baseline = calculate(quotes)
    repeated = calculate([*quotes, quotes[0]])
    assert repeated["payout_curve"] == baseline["payout_curve"]
    conflict = calculate([*quotes, replace(quotes[0], open_interest=999)])
    assert conflict["strike"] is None and conflict["reason"] == "conflicting_oi"


def test_one_sided_received_listing_is_not_fabricated_as_a_missing_contract():
    quotes = [OptionQuote(EXPIRY, 100, "call", open_interest=10)]
    result = calculate(quotes)
    assert result["status"] == "ok" and result["coverage"]["option_count"] == 1
    assert result["coverage"]["scope"] == "received_option_chain"


def point(day, value, *, version=MAX_PAIN_VERSION, **extra):
    return {
        "timestamp": (NOW - timedelta(days=day)).isoformat(),
        "source_expiry": EXPIRY,
        "source_provider": "deribit",
        "max_pain_strike": value,
        "max_pain_contract_version": version,
        "max_pain_status": "ok",
        "call_wall_strike": 90000,
        "put_wall_strike": 70000,
        **extra,
    }


def test_legacy_history_projection_preserves_independent_series_and_original_bytes():
    points = [point(2, 70000, version=None), point(1, 75000)]
    original = deepcopy(points)
    view = verified_max_pain_history(points)
    assert points == original
    assert [p["max_pain_strike"] for p in view] == [None, 75000]
    assert all(p["call_wall_strike"] == 90000 for p in view)
    assert max_pain_movement(view) == "data_insufficient"
    assert verified_max_pain_history(view) == view


@pytest.mark.parametrize(
    "change",
    [
        {"max_pain_strike": None},
        {"source_provider": "okx"},
        {"source_expiry": "2027-01-29"},
    ],
)
def test_missing_or_switched_scope_breaks_migration_instead_of_borrowing_older_points(change):
    points = [point(3, 65000), point(2, 70000), point(1, 75000, **change)]
    assert max_pain_movement(points) == "data_insufficient"
    assert max_pain_movement(points[:2]) == "rising"


def source_options(missing=False):
    rows = []
    for expiry in (EXPIRY, "2027-01-29"):
        for side, delta in (("call", 0.25), ("put", -0.25)):
            row = quote(value="50")
            row.expiry, row.option_type = expiry, side
            row.instrument = f"BTC-{expiry}-80000-{side}"
            row.delta, row.open_interest = delta, Decimal(100)
            set_quote_prices(row, 1600, 1600, 1600, NOW)
            rows.append(row)
    if missing:
        rows[0].open_interest = None
    return rows


def dashboard(missing=False, history=()):
    return BtcDerivativesService().build_dashboard(
        live_snapshot=LiveSnapshotEnvelope(
            snapshot_state="live",
            options=source_options(missing),
            data_timestamp=NOW,
            primary_option_provider="deribit",
            key_level_history=list(history),
        ),
        expiry_mode="fixed",
        expiry=EXPIRY,
    )


def test_only_affected_expiry_loses_payout_while_price_iv_and_other_terms_survive():
    baseline = dashboard()
    result = dashboard(True)
    assert result.options.max_pain["strike"] is None
    ladder = result.options.maturity_ladder
    assert ladder[0]["max_pain"] is None and ladder[1]["max_pain"] == 80000
    assert ladder[0]["data_status"] == "partial" and ladder[1]["data_status"] == "ok"
    assert ladder[0]["max_pain_evidence"]["reason"] == "missing_oi"
    assert result.options.metrics["skew_25d"] == baseline.options.metrics["skew_25d"]
    assert result.hedge_context == baseline.hedge_context
    for field in ("put_protection_cost_pct", "call_protection_cost_pct", "debit_spread_cost_pct"):
        assert (
            result.options.metrics["constant_maturity_protection_cost"][field]
            == (baseline.options.metrics["constant_maturity_protection_cost"][field])
        )
    assert result.options.walls["put_wall_strike"] == 80000
    assert result.options.metrics["options_wall_signal"]["max_pain_today"] is None
    assert result.options.metrics["max_pain_movement"] == "data_insufficient"
    assert result.data_timestamp == baseline.data_timestamp


def legacy_payload():
    payload = dashboard(history=[point(2, 70000), point(1, 75000)]).model_dump(mode="json")
    payload["options"]["max_pain"].pop("contract_version")
    for row in payload["options"]["maturity_ladder"]:
        row.pop("max_pain_evidence")
    chart = payload["options"]["charts"]["key_levels_history"]
    for item in chart["metadata"]["points"]:
        item.pop("max_pain_contract_version")
    payload["options"]["metrics"]["options_wall_signal"].pop("max_pain_contract_version")
    return payload


def test_old_published_claims_are_withdrawn_without_overwriting_or_hiding_other_inputs():
    payload = legacy_payload()
    original = deepcopy(payload)
    view, refresh = project_cached_max_pain(payload)
    assert refresh and payload == original and view["snapshot_state"] == "stale"
    assert view["options"]["max_pain"]["strike"] is None
    assert all(row["max_pain"] is None for row in view["options"]["maturity_ladder"])
    assert view["options"]["chain"] == original["options"]["chain"]
    assert view["futures"] == original["futures"]
    assert view["hedge_context"] == original["hedge_context"]
    assert view["options"]["walls"] == original["options"]["walls"]
    before = original["options"]["charts"]["key_levels_history"]
    after = view["options"]["charts"]["key_levels_history"]
    for old, new in zip(before["datasets"], after["datasets"], strict=True):
        assert new["data"] == ([None, None] if old["label"] == "Max Pain" else old["data"])
    assert view["generated_at"] == original["generated_at"]
    assert view["data_timestamp"] == original["data_timestamp"]
    assert view["joint_analysis"]["evidence_groups"]["hedge_cost"]["cost_state"] == "unrated"
    assert project_cached_max_pain(view) == (view, False)


def test_current_contract_keeps_identical_display_without_creating_refresh():
    payload = cost_dashboard(1600).model_dump(mode="json")
    view, refresh = project_cached_max_pain(payload)
    assert not refresh and view is payload


@pytest.mark.parametrize("claim", ["card", "annotation"])
def test_old_orphan_price_cannot_survive_only_in_a_card_or_plot_annotation(claim):
    payload = dashboard().model_dump(mode="json")
    payload["options"]["max_pain"] = {}
    for row in payload["options"]["maturity_ladder"]:
        row["max_pain"] = None
    if claim == "card":
        for chart in payload["options"]["charts"].values():
            chart["annotations"] = []
    else:
        payload["options"]["key_level_cards"] = []
    view, refresh = project_cached_max_pain(payload)
    assert refresh and view["options"]["max_pain"]["strike"] is None
    assert not any(
        card["id"] == "max_pain" and card["value"] is not None
        for card in view["options"]["key_level_cards"]
    )
    assert not any(
        item.get("label") == "Max Pain"
        for chart in view["options"]["charts"].values()
        for item in chart.get("annotations", [])
    )


def test_unverifiable_history_only_chart_becomes_a_compact_empty_state_without_refresh():
    payload = {
        "options": {
            "charts": {
                "key_levels_history": {
                    "status": "ok",
                    "labels": ["2026-10-29"],
                    "datasets": [{"label": "Max Pain", "data": [75000]}],
                    "metadata": {
                        "updated_at": NOW.isoformat(),
                        "points": [point(1, 75000, version=None)],
                    },
                }
            }
        }
    }
    view, refresh = project_cached_max_pain(payload)
    chart = view["options"]["charts"]["key_levels_history"]
    assert not refresh and chart["status"] == "data_insufficient"
    assert chart["datasets"][0]["data"] == [None]
    assert chart["metadata"]["updated_at"] is None
    assert "joint_analysis" not in view


def test_orphan_migration_without_price_is_not_retained_as_confident_evidence():
    from test_btc_derivatives_overview import analysis

    source = analysis(price_oi_state="price_down_oi_up", skew_state="put_skew_high")
    view, refresh = project_cached_max_pain({"joint_analysis": source})
    assert not refresh
    assert view["joint_analysis"]["max_pain_movement"] == "data_insufficient"
    assert (
        view["joint_analysis"]["evidence_groups"]["futures"] == source["evidence_groups"]["futures"]
    )
    assert project_cached_max_pain(view) == (view, False)


@pytest.mark.asyncio
async def test_published_get_projects_in_memory_and_only_uses_existing_stable_refresh(monkeypatch):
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
    assert result.options.max_pain["strike"] is None
    service.enqueue_refresh.assert_called_once()
    collector.snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [False, True])
async def test_new_history_records_scope_and_version_without_rewriting_existing_archive(
    tmp_path, missing
):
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
        records=[point(1, 75000, version=None)],
    )
    original = {path: path.read_bytes() for path in (tmp_path / "archive").rglob("*.gz")}
    envelope = LiveSnapshotEnvelope(
        snapshot_state="live",
        options=source_options(missing),
        data_timestamp=NOW,
        primary_option_provider="deribit",
    )
    reader = BtcDerivativesLiveService(
        collector=SimpleNamespace(
            snapshot=AsyncMock(return_value=envelope), archive=archive, cache=cache
        )
    )
    reader._publish_dashboard = AsyncMock()
    result = await reader.dashboard(force=True, expiry_mode="fixed", expiry=EXPIRY)
    newest = cache.read_history()[-1]
    assert newest["max_pain_contract_version"] == MAX_PAIN_VERSION
    assert newest["max_pain_status"] == ("data_insufficient" if missing else "ok")
    assert newest["max_pain_coverage"]["missing_oi_count"] == int(missing)
    assert newest["max_pain_strike"] == (None if missing else "80000")
    assert all(path.read_bytes() == content for path, content in original.items())
    assert result.options.max_pain["contract_version"] == MAX_PAIN_VERSION
