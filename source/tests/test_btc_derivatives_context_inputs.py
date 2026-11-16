"""Producer state packets must reach research without display-text inference."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_btc_max_pain_coverage import dashboard

from app.cache.shared_query_cache import shared_query_cache
from app.services.btc_derivatives.context_inputs import (
    CONTEXT_INPUT_VERSION,
    basis_input_state,
    context_input_packet,
    read_context_inputs,
)
from app.services.btc_derivatives.market_state_engine import (
    build_market_state,
    withdraw_protection_evidence,
)
from app.services.market_context import MarketContextBuilder
from app.services.strategy_unified.derivatives_regime import DerivativesRegimeEngine
from app.services.strategy_unified.unified_service import UnifiedStrategyService


def produced_analysis():
    return build_market_state(
        price_oi_state="price_up_oi_up",
        funding_state="positive_hot",
        iv_state="iv_high",
        skew_state="put_skew_high",
        basis_state="basis_rising",
        hedge_cost_state="expensive",
        wall_movement={},
        max_pain_movement="data_insufficient",
        data_quality_status="live",
    )


def test_packet_is_named_and_copies_actual_existing_producer_states():
    analysis = produced_analysis()
    assert read_context_inputs(analysis) == context_input_packet(
        price_oi_state="price_up_oi_up",
        funding_state="positive_hot",
        iv_state="iv_high",
        skew_state="put_skew_high",
        basis_state="basis_rising",
        hedge_cost_state="unrated",
        data_quality_status="live",
    )
    assert dashboard().joint_analysis["context_inputs"]["contract_version"] == CONTEXT_INPUT_VERSION


@pytest.mark.parametrize("packet", [None, [], {}, {"contract_version": "old"}])
def test_legacy_or_unknown_packets_are_not_guessed_from_prose_or_top_level_keys(packet):
    source = {
        "context_inputs": packet,
        "funding_state": "positive_hot",
        "evidence_groups": {"futures": {"signals": ["positive_hot"]}},
        "summary": "Call wall supports a bullish market",
    }
    original = deepcopy(source)
    assert read_context_inputs(source) == {} and source == original


@pytest.mark.parametrize(
    "values,expected",
    [
        ([], "data_insufficient"),
        ([0], "neutral"),
        ([0.08], "neutral"),
        ([0.08001], "basis_rising"),
        ([-0.05], "neutral"),
        ([float("nan")], "data_insufficient"),
        ([True], "data_insufficient"),
    ],
)
def test_basis_absence_is_not_neutral_and_original_observed_band_remains(values, expected):
    assert basis_input_state(values) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Call Wall near spot",
        "Put Wall selling pressure",
        "support",
        "bullish",
        "short",
        "long",
        "data missing",
    ],
)
def test_explanatory_words_cannot_synthesize_direction_or_confidence(text):
    context = SimpleNamespace(
        derivatives_features={"snapshot_state": "live", "key_levels_axis": {"summary": text}},
        cache_meta={"cache_state": "fresh"},
    )
    dimension = DerivativesRegimeEngine().compute({"4h": context})
    assert dimension.bias == "NEUTRAL" and dimension.confidence == 0
    assert dimension.state == "DATA_MISSING"
    signals = UnifiedStrategyService(SimpleNamespace())._signals_from_dimension(
        "derivatives_regime", dimension, "btc-usdt-perp"
    )
    assert not any(signal.direction in {"LONG", "SHORT"} for signal in signals)


def test_missing_codes_do_not_count_as_observed_coverage_but_real_flat_states_do():
    features = {
        key: "data_insufficient"
        for key in ("funding_state", "oi_state", "skew_state", "basis_state")
    }
    context = SimpleNamespace(derivatives_features=features, cache_meta={"cache_state": "fresh"})
    assert DerivativesRegimeEngine().compute({"4h": context}).confidence == 0
    for state in ("flat", "flat_oi_up", "flat_oi_down"):
        features["oi_state"] = state
        dimension = DerivativesRegimeEngine().compute({"4h": context})
        assert dimension.bias == "NEUTRAL" and dimension.confidence == 85


def test_protection_withdrawal_also_withdraws_only_the_named_cost_state():
    source = produced_analysis()
    original = deepcopy(source)
    view = withdraw_protection_evidence(source)
    assert source == original
    assert read_context_inputs(view)["hedge_cost_state"] == "data_insufficient"
    for key in ("funding_state", "price_oi_state", "skew_state", "basis_state", "iv_state"):
        assert read_context_inputs(view)[key] == read_context_inputs(source)[key]


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.asyncio
async def test_market_context_reads_published_packet_without_work_and_keeps_independent_pcr(
    monkeypatch, legacy
):
    await shared_query_cache.clear()
    analysis = produced_analysis()
    if legacy:
        analysis.pop("context_inputs")
    source = SimpleNamespace(
        cache_state="fresh",
        snapshot_state="live",
        data_timestamp=datetime.now(timezone.utc),
        joint_analysis=analysis,
        options={"metrics": {"put_call_ratios": {"put_call_oi_ratio": 0.8}}},
        hedge_context={},
    )
    original = deepcopy(source.__dict__)
    reader = AsyncMock(return_value=source)
    forbidden = AsyncMock(side_effect=AssertionError("Context tried to build or collect"))
    monkeypatch.setattr(
        "app.services.market_context.btc_derivatives_live_service.read_published_dashboard", reader
    )
    monkeypatch.setattr(
        "app.services.market_context.btc_derivatives_live_service.dashboard", forbidden
    )
    monkeypatch.setattr(
        "app.services.market_context.btc_derivatives_live_service.enqueue_refresh", forbidden
    )
    monkeypatch.setattr(
        "app.services.market_context.ChipStructureService.analyze", AsyncMock(return_value={})
    )
    monkeypatch.setattr(
        "app.services.market_context.MacroOverviewService.build_overview",
        AsyncMock(return_value=SimpleNamespace(model_dump=lambda **kwargs: {})),
    )
    try:
        context = await asyncio.wait_for(
            MarketContextBuilder(SimpleNamespace()).get_context("btc-usdt-perp", "4h"), timeout=2
        )
        features = context.derivatives_features
        if legacy:
            assert features["funding_state"] is None and features["oi_state"] is None
        else:
            assert features["input_state_contract_version"] == CONTEXT_INPUT_VERSION
            assert features["funding_state"] == "positive_hot"
            assert features["oi_state"] == "price_up_oi_up"
            assert features["skew_state"] == "put_skew_high"
            assert features["basis_state"] == "basis_rising"
            assert features["hedge_cost_state"] == "unrated"
            assert features["data_quality_status"] == "live"
            dimension = DerivativesRegimeEngine().compute({"4h": context})
            signals = UnifiedStrategyService(SimpleNamespace())._signals_from_dimension(
                "derivatives_regime", dimension, "btc-usdt-perp"
            )
            assert signals and all(
                signal.metadata["context_input_contract_version"] == CONTEXT_INPUT_VERSION
                for signal in signals
            )
        assert features["put_call_ratios"] == {"put_call_oi_ratio": 0.8}
        assert source.__dict__ == original and reader.await_count == 1
        forbidden.assert_not_awaited()
    finally:
        producers = list(shared_query_cache._inflight.values())
        for task in producers:
            task.cancel()
        await asyncio.gather(*producers, return_exceptions=True)
        await shared_query_cache.clear()
