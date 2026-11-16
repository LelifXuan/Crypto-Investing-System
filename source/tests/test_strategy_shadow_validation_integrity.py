"""Shadow comparisons must not manufacture coverage or calibrated probabilities."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_strategy_pcr_provenance import inputs, legacy_payload

from app.api.dependencies import get_db_session
from app.core.config import settings
from app.core.db import DatabaseManager
from app.db.models.instrument import Instrument
from app.db.models.market import MarketCandle, StrategyDecision, StrategyDecisionOutcome
from app.main import create_app
from app.repositories.market_repository import MarketRepository
from app.services.strategy_signal.rule_version import UNIFIED_MODEL_VERSION
from app.services.strategy_unified.shadow_validation import (
    ShadowValidationService,
    project_cached_shadow_validation,
)

START = datetime(2026, 1, 1, tzinfo=UTC)


def decision(key, mode, at, *, evidence=(), safety=True, input_hash=None):
    return SimpleNamespace(
        decision_id=key,
        decision_ts=at,
        direction="LONG",
        model_version=(UNIFIED_MODEL_VERSION if mode == "active" else "auditable-rules-v3-shadow"),
        instrument_id="btc-usdt-perp",
        timeframe="4h",
        current_price=Decimal("100"),
        confidence_score=Decimal("70"),
        input_hash=input_hash,
        evidence_json=list(evidence) if evidence is not None else None,
        payload_json={
            "evaluation_mode": mode,
            "safety_gate_passed": safety,
            "confidence_kind": "evidence_quality",
            "confidence_is_probability": False,
        },
    )


def outcome(key, value="0.02"):
    return SimpleNamespace(
        decision_id=key,
        bars_6_return=Decimal(value) + Decimal("0.001"),
        attribution_json={
            "outcome_version": "shadow-outcome-v3",
            "cost_assumption": {
                "kind": "combined_round_trip_fraction",
                "fraction": "0.001",
                "net_return": value,
            },
        },
    )


class Repository:
    def __init__(self, decisions, outcomes):
        self.decisions = decisions
        self.outcomes = outcomes

    async def list_strategy_decisions(self, **kwargs):
        return self.decisions

    async def list_strategy_decision_outcomes(self, **kwargs):
        return self.outcomes


@pytest.mark.asyncio
async def test_previous_active_model_is_preserved_but_excluded_from_current_cohort():
    old = decision("old", "active", START)
    old.model_version = "legacy-cross-horizon-v2"
    current = decision("current", "active", START + timedelta(days=1))
    report = await ShadowValidationService(
        Repository([old, current], [outcome("old"), outcome("current")])
    ).build_report()
    assert report["metrics"]["active"]["evaluated_decisions"] == 1
    assert old.model_version == "legacy-cross-horizon-v2"


@pytest.mark.asyncio
async def test_active_span_cannot_supply_shadow_30_day_gate_or_calibration():
    decisions = [
        decision("active-0", "active", START),
        decision("active-1", "active", START + timedelta(days=120)),
        *(
            decision(f"shadow-{i}", "shadow", START + timedelta(days=120, hours=4 * i))
            for i in range(120)
        ),
    ]
    repository = Repository(decisions, [outcome(row.decision_id) for row in decisions])
    report = await ShadowValidationService(repository).build_report()

    assert report["active_span_days"] == 120
    assert report["shadow_span_days"] == 19.83
    assert report["gates"]["history_90_days"] is False
    assert report["history_coverage_status"] == "unverified"
    assert report["gates"]["shadow_30_days"] is False
    assert report["gates"]["shadow_120_decisions"] is True
    assert report["metrics"]["active"]["brier_score"] is None
    assert report["metrics"]["shadow"]["brier_score"] is None
    assert report["gates"]["brier_not_worse"] is False
    assert report["status"] == "collecting"


@pytest.mark.asyncio
async def test_only_proven_consumed_pcr_is_included_in_shadow_cohort():
    valid = {
        "indicator_key": "put_call_oi_ratio",
        "usage_status": "used",
        "direction": "LONG",
        "metadata": {"option_aggregate": inputs("80")},
    }
    invalid = deepcopy(valid)
    invalid["metadata"]["option_aggregate"]["call_oi"] = None
    wrong_direction = {**valid, "direction": "SHORT"}
    diagnostic = {**invalid, "usage_status": "diagnostic"}
    decisions = [
        decision("valid", "shadow", START, evidence=[valid]),
        decision("invalid", "shadow", START + timedelta(days=1), evidence=[invalid]),
        decision("contradictory", "shadow", START + timedelta(days=2), evidence=[wrong_direction]),
        decision("diagnostic", "shadow", START + timedelta(days=3), evidence=[diagnostic]),
        decision("unknown", "shadow", START + timedelta(days=4), evidence=None),
    ]
    original = deepcopy(decisions)
    repository = Repository(decisions, [outcome(row.decision_id) for row in decisions])
    report = await ShadowValidationService(repository).build_report()

    assert report["metrics"]["shadow"]["evaluated_decisions"] == 2
    assert report["excluded_shadow_decisions"] == 3
    assert report["shadow_span_days"] == 3
    assert decisions == original


@pytest.mark.asyncio
async def test_missing_safety_and_missing_outcomes_cannot_become_success_or_zero():
    decisions = [
        decision("active", "active", START),
        decision("shadow", "shadow", START + timedelta(days=31), safety=None),
    ]
    report = await ShadowValidationService(Repository(decisions, [])).build_report()
    assert report["safety_gate_pass_rate"] is None
    assert report["gates"]["safety_gate_100pct"] is False
    assert report["metrics"]["shadow"]["direction_hit_rate"] is None
    assert report["metrics"]["shadow"]["net_expected_return"] is None
    assert report["status"] == "collecting"


@pytest.mark.asyncio
async def test_model_comparison_requires_same_inputs_and_decision_times():
    active = decision("active", "active", START, input_hash="same")
    shadow = decision("shadow", "shadow", START, input_hash="same")
    repository = Repository([active, shadow], [outcome("active"), outcome("shadow")])
    report = await ShadowValidationService(repository).build_report()
    assert report["paired_sample_count"] == 1
    assert report["gates"]["matched_sample_cohort"] is True
    assert report["gates"]["hit_rate_not_worse"] is True
    assert report["status"] == "collecting"  # No calibrated probability or complete history.

    shadow.decision_ts += timedelta(hours=4)
    report = await ShadowValidationService(repository).build_report()
    assert report["gates"]["matched_sample_cohort"] is False
    assert report["gates"]["hit_rate_not_worse"] is False

    shadow.decision_ts = active.decision_ts
    shadow.current_price = Decimal("101")
    report = await ShadowValidationService(repository).build_report()
    assert report["gates"]["matched_sample_cohort"] is False


@pytest.mark.asyncio
async def test_missing_and_nonfinite_outcomes_are_excluded_but_real_zero_is_retained():
    decisions = [decision(str(i), "shadow", START + timedelta(hours=4 * i)) for i in range(3)]
    outcomes = [outcome("0", "0"), outcome("1", "NaN"), outcome("2")]
    outcomes[-1].attribution_json["cost_assumption"]["net_return"] = None
    report = await ShadowValidationService(Repository(decisions, outcomes)).build_report()
    assert report["metrics"]["shadow"]["evaluated_decisions"] == 1
    assert report["metrics"]["shadow"]["net_expected_return"] == 0


def test_old_cached_validation_is_withdrawn_without_changing_the_published_snapshot():
    payload = {
        "snapshot_key": "unchanged",
        "trade_decision": {"permission": "conditional"},
        "shadow_evaluation": {
            "candidate_conclusion": {"direction": "LONG"},
            "validation": {"status": "eligible_for_manual_cutover", "gates": {"old": True}},
        },
    }
    original = deepcopy(payload)
    view = project_cached_shadow_validation(payload)
    assert payload == original
    assert view["snapshot_key"] == original["snapshot_key"]
    assert view["trade_decision"] == original["trade_decision"]
    assert view["shadow_evaluation"]["candidate_conclusion"] == {"direction": "LONG"}
    assert view["shadow_evaluation"]["validation"] == {
        "status": "collecting",
        "reason": "legacy_validation_unverified",
    }
    assert project_cached_shadow_validation(view) is view


def test_validation_endpoint_exposes_version_and_missing_values_in_openapi(monkeypatch):
    from app.api.v1.endpoints import strategy

    async def session():
        yield object()

    monkeypatch.setattr(strategy, "MarketRepository", lambda _: Repository([], []))
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = session
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/shadow-validation")
        schema = client.get("/openapi.json").json()
    assert response.status_code == 200
    report = response.json()
    assert report["contract_version"] == "strategy-shadow-validation-v3"
    assert report["status"] == "collecting"
    assert report["metrics"]["shadow"]["brier_score"] is None
    assert schema["paths"]["/api/v1/strategy/shadow-validation"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["$ref"].endswith("/ShadowValidationRead")


def test_unified_get_withdraws_legacy_eligibility_without_writing(monkeypatch):
    from app.api.v1.endpoints import strategy

    payload = legacy_payload()
    # This test targets old shadow validation inside a current-rule snapshot;
    # prior strategy rules have their own read-only rebuild contract.
    payload["model_version"] = UNIFIED_MODEL_VERSION
    payload["signal_coverage"][1]["value"] = inputs("120")
    payload["shadow_evaluation"]["validation"] = {
        "status": "eligible_for_manual_cutover",
        "gates": {"shadow_30_days": True},
    }
    original = deepcopy(payload)
    now = datetime.now(UTC)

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
        return view, False

    def forbidden(*args, **kwargs):
        raise AssertionError("The read projection must not fetch, write or enqueue work")

    monkeypatch.setattr(strategy.MarketRepository, "get_page_snapshot_cache", cached)
    monkeypatch.setattr(strategy.MarketRepository, "upsert_page_snapshot_cache", forbidden)
    monkeypatch.setattr(strategy, "enqueue_unified_rebuild", forbidden)
    monkeypatch.setattr(strategy, "_guard_cached_strategy", guard)
    app = create_app(enable_lifespan=False)
    app.dependency_overrides[get_db_session] = session
    with TestClient(app) as client:
        response = client.get("/api/v1/strategy/unified?instrument_id=btc-usdt-perp")
    assert response.status_code == 200
    view = response.json()
    assert view["shadow_evaluation"]["validation"]["reason"] == "legacy_validation_unverified"
    assert view["trade_decision"] == original["trade_decision"]
    assert view["opportunity_decisions"] == original["opportunity_decisions"]
    assert view["snapshot_key"] == original["snapshot_key"]
    assert payload == original


@pytest.mark.asyncio
async def test_legacy_outcomes_do_not_enter_the_new_evaluation_cohort():
    row = decision("old", "shadow", START)
    old = outcome("old")
    old.attribution_json = {"no_lookahead": True}
    report = await ShadowValidationService(Repository([row], [old])).build_report()
    assert report["metrics"]["shadow"]["evaluated_decisions"] == 0
    assert report["metrics"]["shadow"]["net_expected_return"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tamper", ["fraction", "net_return", "fee_fraction", "kind"])
async def test_inconsistent_cost_assumptions_do_not_enter_the_report(tamper):
    row = decision("one", "shadow", START)
    item = outcome("one")
    item.attribution_json["cost_assumption"][tamper] = "0.2"
    report = await ShadowValidationService(Repository([row], [item])).build_report()
    assert report["metrics"]["shadow"]["evaluated_decisions"] == 0


@pytest.mark.asyncio
async def test_versioned_outcome_lookup_excludes_duplicate_and_legacy_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'versions.db'}")
    database = DatabaseManager()
    await database.connect()
    try:
        await database.create_tables(StrategyDecisionOutcome.__table__)
        async with database.writer_session() as session:
            session.add_all(
                [
                    StrategyDecisionOutcome(
                        decision_id="one", attribution_json={"outcome_version": "shadow-outcome-v2"}
                    )
                    for _ in range(20)
                ]
                + [
                    StrategyDecisionOutcome(
                        decision_id=key, attribution_json={"outcome_version": "shadow-outcome-v3"}
                    )
                    for key in ("one", "duplicate", "duplicate")
                ]
            )
        async with database.session() as session:
            rows = await MarketRepository(session).list_strategy_decision_outcomes(
                decision_ids=["one", "duplicate", *(f"missing-{i}" for i in range(501))],
                outcome_version="shadow-outcome-v3",
                limit=503,
            )
        assert [row.decision_id for row in rows] == ["one"]
    finally:
        await database.disconnect()


@pytest.mark.asyncio
async def test_shadow_outcome_requires_one_source_contiguous_closed_4h_candles():
    at = START + timedelta(minutes=1)
    row = decision("d1", "shadow", at)
    row.current_price = Decimal("100")
    row.instrument_id = "btc-usdt-perp"
    row.timeframe = "4h"
    candles = [
        SimpleNamespace(
            ts_open=START + timedelta(hours=4 * (i + 1)),
            source="source-a",
            open=Decimal("100"),
            high=Decimal("103"),
            low=Decimal("99"),
            close=Decimal("102"),
        )
        for i in range(24)
    ]

    class CandleRepository:
        async def list_candles_filtered(self, **kwargs):
            return candles

    service = ShadowValidationService(CandleRepository())
    closed_at = START + timedelta(hours=100)
    result = await service._outcome_for(row, now=closed_at)
    assert result is not None
    assert result.attribution_json["outcome_version"] == "shadow-outcome-v3"
    assert result.attribution_json["source"] == "source-a"
    assert result.bars_6_return == Decimal("0.02000000")
    assert result.fee_adjusted_return is None
    assert result.slippage_adjusted_return is None
    assert result.attribution_json["cost_assumption"] == {
        "kind": "combined_round_trip_fraction",
        "fraction": "0.001",
        "fee_fraction": None,
        "slippage_fraction": None,
        "net_return": "0.01900000",
    }
    assert await service._outcome_for(row, now=closed_at - timedelta(seconds=1)) is None

    candles[10].ts_open += timedelta(hours=4)  # A duplicate and a missing bar cannot be bridged.
    assert await service._outcome_for(row, now=closed_at) is None
    candles[10].ts_open -= timedelta(hours=4)
    candles[10].source = "source-b"
    assert await service._outcome_for(row, now=closed_at) is None
    candles[10].source = "source-a"
    candles[10].close = Decimal("0")
    assert await service._outcome_for(row, now=closed_at) is None


@pytest.mark.asyncio
async def test_concurrent_refresh_publishes_once_and_preserves_legacy_outcome(
    tmp_path, monkeypatch
):
    from app.api.v1.endpoints import strategy

    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    database = DatabaseManager()
    await database.connect()
    try:
        await database.create_tables(
            Instrument.__table__,
            MarketCandle.__table__,
            StrategyDecision.__table__,
            StrategyDecisionOutcome.__table__,
        )
        async with database.writer_session() as session:
            session.add(
                Instrument(
                    instrument_id="btc-usdt-perp",
                    venue="fixture",
                    symbol="BTC-USDT",
                    asset_class="crypto",
                    base_ccy="BTC",
                    quote_ccy="USDT",
                    settle_ccy="USDT",
                    tick_size=Decimal("0.01"),
                    lot_size=Decimal("0.001"),
                )
            )
            await session.flush()
            session.add(
                StrategyDecision(
                    decision_id="shadow-1",
                    instrument_id="btc-usdt-perp",
                    timeframe="4h",
                    decision_ts=START + timedelta(minutes=1),
                    current_price=Decimal("100"),
                    action="observe",
                    direction="LONG",
                    model_version="auditable-rules-v3-shadow",
                    config_version="manual-cutover-v1",
                    input_hash="fixture-input",
                    evidence_json=[],
                    conflict_json=[],
                    action_plan_json={},
                    payload_json={"evaluation_mode": "shadow", "safety_gate_passed": True},
                )
            )
            session.add(
                StrategyDecisionOutcome(
                    decision_id="shadow-1",
                    slippage_adjusted_return=Decimal("0.01"),
                    attribution_json={"no_lookahead": True},
                )
            )
            session.add_all(
                [
                    MarketCandle(
                        instrument_id="btc-usdt-perp",
                        timeframe="4h",
                        ts_open=START + timedelta(hours=4 * (i + 1)),
                        source="source-a",
                        open=Decimal("100"),
                        high=Decimal("103"),
                        low=Decimal("99"),
                        close=Decimal("102"),
                        volume=Decimal("1"),
                    )
                    for i in range(24)
                ]
            )

        monkeypatch.setattr(strategy, "db_manager", database)
        original_prepare = ShadowValidationService.prepare_outcomes
        both_prepared = asyncio.Event()
        prepared_count = 0

        async def synchronize_prepare(self, *args, **kwargs):
            nonlocal prepared_count
            result = await original_prepare(self, *args, **kwargs)
            prepared_count += 1
            if prepared_count == 2:
                both_prepared.set()
            await asyncio.wait_for(both_prepared.wait(), timeout=10)
            return result

        monkeypatch.setattr(ShadowValidationService, "prepare_outcomes", synchronize_prepare)

        async def refresh():
            async with database.session() as session:
                return await strategy.refresh_shadow_validation(
                    instrument_id="btc-usdt-perp", session=session, _=None
                )

        reports = await asyncio.gather(refresh(), refresh())
        assert sum(report["update"]["created"] for report in reports) == 1
        async with database.session() as session:
            rows = (await session.execute(select(StrategyDecisionOutcome))).scalars().all()
        assert len(rows) == 2
        assert rows[0].attribution_json == {"no_lookahead": True}
        assert rows[1].attribution_json["outcome_version"] == "shadow-outcome-v3"
        assert len(rows[1].attribution_json["input_candles"]) == 24
    finally:
        await database.disconnect()
