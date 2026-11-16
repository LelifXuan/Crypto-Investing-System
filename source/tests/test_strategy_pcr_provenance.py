"""A numeric legacy PCR cannot masquerade as a proven current shadow input."""

import json
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from test_btc_derivatives_wall_max_pain import _quotes
from test_strategy_fifteen_drawers_browser import _payload
from test_strategy_unified_service import _bundle, _context

from app.api.dependencies import get_db_session
from app.main import create_app
from app.services.btc_derivatives.option_aggregates import option_aggregates
from app.services.btc_derivatives.options_metrics import chain_rows_for_expiry
from app.services.strategy_signal.rule_version import UNIFIED_MODEL_VERSION
from app.services.strategy_unified.cached_pcr_projection import project_cached_pcr_shadow
from app.services.strategy_unified.direction_resolution import (
    ModuleSignal,
    derivatives_subsignals_from_features,
)
from app.services.strategy_unified.opportunity_scanner import _extract_scan_item
from app.services.strategy_unified.pcr_provenance import verified_pcr_value
from app.services.strategy_unified.unified_service import UnifiedStrategyService


def inputs(put="80"):
    quotes = [replace(quote, provider="deribit") for quote in _quotes()]
    first = True
    for index, quote in enumerate(quotes):
        if quote.option_type == "put":
            quotes[index] = replace(quote, open_interest=Decimal(put) if first else Decimal(0))
            first = False
    return option_aggregates(chain_rows_for_expiry(quotes, quotes[0].expiry), source_quotes=quotes)[
        "ratios"
    ]


def pcr_signals(ratios):
    return [
        signal
        for signal in derivatives_subsignals_from_features(
            {"put_call_ratios": ratios, "data_timestamp": "2026-10-30T00:00:00Z"},
            instrument_id="btc-usdt-perp",
            asset_scope="exact",
        )
        if signal.indicator_key == "put_call_oi_ratio"
    ]


@pytest.mark.parametrize(
    "put,direction",
    [
        ("0", "LONG"),
        ("79", "LONG"),
        ("80", "LONG"),
        ("81", "NEUTRAL"),
        ("119", "NEUTRAL"),
        ("120", "SHORT"),
        ("121", "SHORT"),
    ],
)
def test_complete_native_inputs_keep_original_bands_and_frozen_provenance(put, direction):
    source = inputs(put)
    signals = pcr_signals(source)
    assert len(signals) == 1 and signals[0].direction == direction
    assert signals[0].metadata["observed_at"] == "2026-10-30T00:00:00Z"
    original = deepcopy(source)
    source["coverage"]["open_interest"]["call"]["status"] = "partial"
    assert signals[0].metadata["option_aggregate"] == original


@pytest.mark.parametrize(
    "path,value",
    [
        (("contract_version",), None),
        (("contract_version",), "future-version"),
        (("coverage",), []),
        (("coverage", "scope"), "whole_exchange"),
        (("coverage", "provider"), ""),
        (("coverage", "expiry"), "invalid"),
        (("coverage", "received_option_count"), 1),
        (("coverage", "open_interest", "call", "status"), "partial"),
        (("coverage", "open_interest", "put", "status"), "unavailable"),
        (("coverage", "open_interest", "call", "option_count"), True),
        (("coverage", "open_interest", "call", "available_count"), 1),
        (("coverage", "open_interest", "put", "conflicting_count"), 1),
        (("coverage", "open_interest", "put", "reason"), "missing_value"),
        (("call_oi",), None),
        (("call_oi",), 0),
        (("put_oi",), -1),
        (("put_oi",), True),
        (("total_oi",), "179.999999999999999999"),
        (("put_call_oi_ratio",), None),
        (("put_call_oi_ratio",), True),
        (("put_call_oi_ratio",), "NaN"),
        (("put_call_oi_ratio",), "Infinity"),
        (("put_call_oi_ratio",), 2),
    ],
)
def test_absent_partial_or_contradictory_proof_cannot_confirm(path, value):
    source = inputs()
    group = source
    for key in path[:-1]:
        group = group[key]
    group[path[-1]] = value
    assert verified_pcr_value(source) is None and pcr_signals(source) == []


def test_volume_gaps_do_not_withdraw_independently_complete_oi():
    source = inputs()
    source["coverage"]["volume_24h"] = {"call": {"status": "partial"}}
    assert verified_pcr_value(source) == 0.8 and pcr_signals(source)[0].direction == "LONG"
    assert pcr_signals({"put_call_oi_ratio": 2}) == []


def test_large_exact_aggregate_is_not_rejected_as_one_native_quote():
    source = inputs()
    source.update(
        call_oi="1" + "0" * 102,
        put_oi="8" + "0" * 101,
        total_oi="18" + "0" * 101,
        put_call_oi_ratio=0.8,
    )
    assert verified_pcr_value(source) == 0.8


def legacy_payload(asset="btc"):
    payload = _payload(asset)
    # The PCR projection is exercised on a complete price snapshot; its
    # derivatives proof is the independently unverified part of this fixture.
    for node in payload["timeframe_stack"]:
        node.update(current_price="102", raw_status={"cache_state": "fresh"})
    payload["timeframe_stack"].append(
        {"timeframe": "15m", "current_price": "102", "raw_status": {"cache_state": "fresh"}}
    )
    signal = ModuleSignal(
        module="derivatives",
        indicator_key="put_call_oi_ratio",
        horizon="tactical",
        window="4h",
        direction="SHORT",
        signal_role="derivatives_confirmation",
        action_effect="confirm",
        confidence=55,
        score=56,
        freshness="fresh",
        source_page="btc_derivatives",
        instrument_id="btc-usdt-perp",
        asset_scope="exact",
    ).as_dict()
    payload.update(
        signal_coverage=[
            signal,
            {
                "indicator_key": "put_call_ratios",
                "window": "4h",
                "source_page": "btc_derivatives",
                "coverage_kind": "input_indicator",
                "usage_status": "used",
                "value": {"put_call_oi_ratio": 2},
            },
        ],
        direction_resolution={
            "tactical_direction": "SHORT",
            "permission": "allow",
            "affects_active_decision": False,
            "evaluation_mode": "shadow",
        },
        cross_validation={
            "status": "conflicted",
            "matrix": [
                {"module": "derivatives", "direction": "SHORT", "short": 30},
                {"module": "technical", "direction": "LONG", "long": 70},
            ],
            "conflicts": [{"type": "cross_module_direction_conflict"}],
        },
        shadow_evaluation={
            "affects_active_decision": False,
            "candidate_conclusion": {"tactical_direction": "SHORT"},
            "validation": {"status": "collecting"},
        },
        market_operation={
            "operation_cards": [
                {"key": "derivatives", "direction": "SHORT"},
                {"key": "technical", "direction": "LONG"},
            ]
        },
        horizon_governance={
            "position_cap": "standard",
            "allowed_sides": ["LONG"],
            "governance_cards": [{"instruction": "old shadow action"}],
            "shadow_allowed_actions": ["short"],
            "shadow_blocked_actions": ["long"],
        },
    )
    return payload


@pytest.mark.parametrize("asset", ["btc", "eth", "hype", "bnb", "okb"])
def test_legacy_projection_does_not_change_fifteen_published_opportunities_or_facts(asset):
    payload = legacy_payload(asset)
    original = deepcopy(payload)
    source_bytes = json.dumps(payload, sort_keys=True)
    view = project_cached_pcr_shadow(payload)
    assert payload == original and json.dumps(payload, sort_keys=True) == source_bytes
    for key in (
        "trade_decision",
        "opportunity_decisions",
        "unified_state",
        "timeframe_stack",
        "snapshot_key",
        "generated_at",
        "cache_state",
        "market_decision_snapshot",
    ):
        assert view[key] == original[key], key
    for timeframe in ("1w", "1d", "4h"):
        assert asdict(
            _extract_scan_item(view, payload["instrument_id"], asset.upper(), timeframe)
        ) == asdict(
            _extract_scan_item(original, payload["instrument_id"], asset.upper(), timeframe)
        )
    assert view["signal_coverage"][0]["usage_status"] == "excluded"
    assert view["signal_coverage"][1]["value"] == {"put_call_oi_ratio": 2}
    assert view["shadow_evaluation"]["status"] == "input_unverified"
    assert "candidate_conclusion" not in view["shadow_evaluation"]
    assert view["cross_validation"]["matrix"] == original["cross_validation"]["matrix"][1:]
    assert view["market_operation"]["operation_cards"] == [
        {"key": "technical", "direction": "LONG"}
    ]
    assert view["horizon_governance"]["position_cap"] == "standard"
    assert view["horizon_governance"]["governance_cards"] == []
    assert project_cached_pcr_shadow(view) is view


def test_verified_old_input_and_new_signal_metadata_remain_readable():
    payload = legacy_payload()
    source = inputs("120")
    payload["signal_coverage"][1]["value"] = source
    assert project_cached_pcr_shadow(payload) is payload
    payload["signal_coverage"][0] = pcr_signals(source)[0].as_dict()
    assert project_cached_pcr_shadow(payload) is payload
    payload["signal_coverage"][0]["metadata"]["option_aggregate"]["call_oi"] = None
    assert project_cached_pcr_shadow(payload)["shadow_evaluation"]["status"] == "input_unverified"


def test_valid_input_does_not_certify_a_contradictory_old_signal_direction():
    payload = legacy_payload()
    payload["signal_coverage"][1]["value"] = inputs("80")
    assert project_cached_pcr_shadow(payload)["shadow_evaluation"]["status"] == "input_unverified"
    assert project_cached_pcr_shadow({"signal_coverage": None}) == {"signal_coverage": None}


def test_ambiguous_source_inputs_do_not_certify_an_old_signal_even_with_same_band():
    payload = legacy_payload()
    payload["signal_coverage"][1]["value"] = inputs("120")
    second = deepcopy(payload["signal_coverage"][1])
    second["value"]["coverage"]["provider"] = "okx"
    payload["signal_coverage"].append(second)
    assert project_cached_pcr_shadow(payload)["shadow_evaluation"]["status"] == "input_unverified"


@pytest.mark.asyncio
async def test_real_unified_builder_changes_only_shadow_evidence_not_active_trade_conditions():
    contexts = {tf: _context(tf) for tf in ("1M", "1w", "1d", "4h", "1h", "15m")}
    bundles = {tf: _bundle(tf, long_score=78, short_score=20, confidence=92) for tf in contexts}
    service = UnifiedStrategyService(SimpleNamespace())
    service.loader.load = AsyncMock(
        return_value={
            "contexts": contexts,
            "bundles": bundles,
            "refresh_state": "cache_only",
            "refresh_limitations": [],
        }
    )
    contexts["4h"].derivatives_features["put_call_ratios"] = inputs("120")
    complete = await service.build_unified_strategy()
    contexts["4h"].derivatives_features["put_call_ratios"] = {"put_call_oi_ratio": 2}
    missing = await service.build_unified_strategy()
    for key in (
        "trade_decision",
        "opportunity_decisions",
        "unified_state",
        "trade_plans",
        "timeframe_stack",
        "horizon_views",
        "risk_alerts",
    ):
        assert missing[key] == complete[key], key
    assert any(row["indicator_key"] == "put_call_oi_ratio" for row in complete["signal_coverage"])
    assert not any(
        row["indicator_key"] == "put_call_oi_ratio" for row in missing["signal_coverage"]
    )
    raw = next(
        row for row in missing["signal_coverage"] if row["indicator_key"] == "put_call_ratios"
    )
    assert raw["usage_status"] == "diagnostic" and raw["value"] == {"put_call_oi_ratio": 2}


def test_published_get_withdraws_only_shadow_without_fetch_write_or_new_refresh(monkeypatch):
    from app.api.v1.endpoints import strategy

    payload = legacy_payload()
    # The derivative proof is legacy while the surrounding rule is current.
    payload["model_version"] = UNIFIED_MODEL_VERSION
    original = deepcopy(payload)
    now = datetime.now(timezone.utc)

    async def session():
        yield object()

    async def cached(self, key):
        return SimpleNamespace(
            payload_json=payload,
            cache_state="fresh",
            status="ready",
            snapshot_at=now,
            expires_at=now + timedelta(hours=1),
        )

    async def guard(repository, instrument, view):
        assert view["shadow_evaluation"]["status"] == "input_unverified"
        return view, False

    def forbidden(*args, **kwargs):
        raise AssertionError("Shadow read projection started source work or wrote facts")

    monkeypatch.setattr(strategy.MarketRepository, "get_page_snapshot_cache", cached)
    monkeypatch.setattr(strategy.MarketRepository, "upsert_page_snapshot_cache", forbidden)
    monkeypatch.setattr(strategy, "enqueue_unified_rebuild", forbidden)
    monkeypatch.setattr(strategy, "_guard_cached_strategy", guard)
    monkeypatch.setattr(UnifiedStrategyService, "build_unified_strategy", forbidden)
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = session
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/unified?instrument_id=btc-usdt-perp")
        schema = client.get("/openapi.json").json()
    assert response.status_code == 200
    result = response.json()
    assert result["cache_state"] == "fresh" and result.get("refresh_job") is None
    assert result["opportunity_decisions"] == original["opportunity_decisions"]
    assert result["trade_decision"] == original["trade_decision"]
    assert result["snapshot_key"] == original["snapshot_key"]
    assert payload == original
    assert (
        "shadow-pcr-proof.v1"
        in schema["components"]["schemas"]["StrategyUnifiedRead"]["properties"][
            "shadow_evaluation"
        ]["description"]
    )
