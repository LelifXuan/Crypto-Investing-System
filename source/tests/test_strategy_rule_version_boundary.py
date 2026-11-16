"""Prior rule versions remain historical and cannot reactivate a new signal."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select
from test_strategy_unified_cache_stale_degraded import _stub_snapshot
from test_writer_api_boundary import owned_api as owned_api

from app.api.v1.endpoints import strategy
from app.db.models.market import StrategySignal
from app.main import create_app
from app.repositories.market_repository import MarketRepository
from app.schemas.refresh import RefreshReceipt
from app.services.cache_registry import (
    strategy_bundle_cache_key,
    strategy_scan_cache_key,
    strategy_unified_cache_key,
)
from app.services.strategy_signal.rule_version import (
    SCAN_RULE_VERSION,
    SIGNAL_MODEL_VERSION,
    UNIFIED_MODEL_VERSION,
)
from app.services.strategy_signal.service import StrategySignalService, StrategySignalUnavailable
from app.services.strategy_signal.snapshot_builder import StrategySnapshotBuilder
from app.services.strategy_unified.opportunity_scanner import OpportunityScanner


def test_rule_change_contract_is_documented_in_openapi():
    schemas = create_app(enable_lifespan=False).openapi()["components"]["schemas"]
    unified = schemas["StrategyUnifiedRead"]["properties"]
    bundle = schemas["StrategyBundleRead"]["properties"]
    assert "rule_version_state" in unified and "historical_trade_plans" in unified
    assert "historical_plan" in unified["opportunity_decisions"]["description"]
    assert "rule_version_state" in bundle and "historical_decision" in bundle


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "version",
    [None, "strategy-signal-v1.7", "strategy-signal-v1.7-rr-only-v2", SIGNAL_MODEL_VERSION],
)
async def test_lower_timeframe_cannot_confirm_with_an_older_rule(version):
    payload = {
        "snapshot": {"config": {"model_versions": {"strategy_model": version}}},
        "decision": {"long_score": 80, "short_score": 20},
    }
    cache = SimpleNamespace(
        payload_json=payload,
        cache_state="fresh",
        status="ready",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    repo = SimpleNamespace(get_page_snapshot_cache=AsyncMock(return_value=cache))
    result = await StrategySnapshotBuilder(repo)._load_lower_tf_snapshot(
        instrument="btc-usdt-perp", lower_tf="1h"
    )
    assert (result is not None) is (version == SIGNAL_MODEL_VERSION)
    cache.cache_state = "stale"
    assert (
        await StrategySnapshotBuilder(repo)._load_lower_tf_snapshot(
            instrument="btc-usdt-perp", lower_tf="1h"
        )
        is None
    )


@pytest.mark.asyncio
async def test_mismatched_rule_configuration_fails_before_building(monkeypatch):
    from app.services.strategy_signal import service

    monkeypatch.setattr(
        service,
        "load_strategy_signal_config",
        lambda: {"model_versions": {"strategy_model": "strategy-signal-v1.7"}},
    )
    with pytest.raises(StrategySignalUnavailable, match="版本与配置不一致"):
        await StrategySignalService(SimpleNamespace()).build_bundle_uncached("btc-usdt-perp", "1h")


@pytest.mark.asyncio
@pytest.mark.parametrize("include_current", [False, True])
async def test_frozen_setups_are_selected_only_for_the_current_rule_version(
    owned_api, include_current
):
    manager, _ = owned_api
    now = datetime.now(UTC)

    def setup(key, version, when):
        return StrategySignal(
            signal_key=key,
            signal_type="strategy_setup",
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            signal_ts=when,
            direction="long",
            signal_state="LONG_TRIGGERED",
            metadata_json={
                "setup_version": "v1.7",
                "model_version": version,
                "setup": {"setup_id": key, "last_lifecycle_state": "LONG_TRIGGERED"},
            },
        )

    async with manager.writer_session() as session:
        session.add(setup("old", "strategy-signal-v1.7", now))
        for index in range(24):
            session.add(
                setup(
                    f"old-{index}",
                    "strategy-signal-v1.7",
                    now - timedelta(milliseconds=index + 1),
                )
            )
        if include_current:
            session.add(setup("current", SIGNAL_MODEL_VERSION, now - timedelta(seconds=1)))
    async with manager.session() as session:
        service = StrategySignalService(MarketRepository(session))
        result = await service._get_active_setup("btc-usdt-perp", "1h")
        assert (result or {}).get("setup_id") == ("current" if include_current else None)
        old = await session.scalar(select(StrategySignal).where(StrategySignal.signal_key == "old"))
        assert old.metadata_json["model_version"] == "strategy-signal-v1.7"
        assert old.signal_state == "LONG_TRIGGERED"


@pytest.mark.asyncio
@pytest.mark.parametrize("old_version", ["strategy-signal-v1.7", None])
async def test_prior_rule_snapshot_stays_historical_and_cannot_be_saved_as_current(
    owned_api, old_version
):
    manager, _ = owned_api
    now = datetime.now(UTC)
    key = strategy_bundle_cache_key("btc-usdt-perp", "1h")
    original = {
        "instrument_id": "btc-usdt-perp",
        "timeframe": "1h",
        "current_price": "100",
        "snapshot": {"config": {"model_versions": {"strategy_model": old_version}}},
        "decision": {
            "strategy_state": "LONG_TRIGGERED",
            "strategy_permission": "allow",
            "primary_strategy": {
                "entry_zone": [99, 101],
                "entry_price": 100,
                "capital_pct": 10,
                "max_leverage": 5,
                "levels": {"entry": 100},
            },
        },
    }
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="strategy",
            instrument_id="btc-usdt-perp",
            timeframe="1h",
            payload_json=original,
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            data_ts=now,
            source_updated_at=now,
            expires_at=now + timedelta(hours=1),
        )
    async with manager.session() as session:
        service = StrategySignalService(MarketRepository(session))
        service.enqueue_refresh = AsyncMock(return_value={"queued_keys": [key]})
        payload = await service.get_bundle("btc-usdt-perp", "1h")
        assert payload["cache_state"] == "stale"
        assert payload["refresh_enqueued"] and payload["refresh_task_key"] == key
        assert payload["decision"]["strategy_state"] != "LONG_TRIGGERED"
        assert payload["decision"]["strategy_permission"] != "allow"
        assert payload["historical_decision"] == original["decision"]
        plan = payload["decision"]["primary_strategy"]
        assert not plan["entry_zone"] and plan["entry_price"] is None and not plan["levels"]
        assert plan["capital_pct"] == plan["max_leverage"] == 0
        with pytest.raises(StrategySignalUnavailable):
            await service.save_signal("btc-usdt-perp", "1h")
        row = await MarketRepository(session).get_page_snapshot_cache(key)
        assert row.payload_json == original


@pytest.mark.asyncio
async def test_prior_unified_rule_is_read_only_non_executable_and_rebuilt(owned_api, monkeypatch):
    manager, app = owned_api
    now = datetime.now(UTC)
    payload = _stub_snapshot(cache_state="fresh", payload_status="ready").payload_json
    payload.update(
        model_version="legacy-cross-horizon-v2",
        trade_decision={
            "status": "READY",
            "permission": "allow",
            "recommended_leverage": 5,
            "entry_zone": [99, 101],
            "execution_price": 100,
        },
        unified_state={"permission": "allow", "position_cap": "standard"},
        horizon_governance={"position_cap": "standard", "allowed_sides": ["LONG"]},
        trade_plans=[
            {
                "permission": "allow",
                "entry_zone": [99, 101],
                "stop_loss": 95,
                "take_profit": [{"price": 110}],
                "position_rule": "standard",
            }
        ],
    )
    payload["opportunity_decisions"]["4h"].update(
        status="READY", permission="allow", side="LONG", entry_zone=[99, 101], levels_active=True
    )
    key = strategy_unified_cache_key("btc-usdt-perp")
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=key,
            page_type="strategy_unified",
            instrument_id="btc-usdt-perp",
            payload_json=payload,
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            data_ts=now,
            source_updated_at=now,
            expires_at=now + timedelta(hours=1),
        )
    calls = []

    def enqueue(instrument, *, reason):
        calls.append((instrument, reason))
        return RefreshReceipt(
            job_id="rule-job", scope="strategy_unified", status="queued", created_at=now
        )

    monkeypatch.setattr(strategy, "enqueue_unified_rebuild", enqueue)
    monkeypatch.setattr(
        strategy,
        "_guard_cached_strategy",
        AsyncMock(side_effect=AssertionError("old rule must not be executed")),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/strategy/unified?instrument_id=btc-usdt-perp")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["cache_state"] == "stale" and result["rule_version_state"] == "historical"
    assert result["refresh_job"]["job_id"] == "rule-job"
    assert result["trade_decision"]["permission"] == "no_trade"
    assert (
        not result["trade_decision"]["entry_zone"]
        and result["trade_decision"]["execution_price"] is None
    )
    assert result["horizon_governance"]["position_cap"] == "no_trade"
    assert (
        not result["trade_plans"][0]["entry_zone"] and result["trade_plans"][0]["stop_loss"] is None
    )
    assert not result["trade_plans"][0]["take_profit"]
    assert result["historical_trade_plans"] == payload["trade_plans"]
    assert result["opportunity_decisions"]["4h"]["permission"] == "observe"
    assert not result["opportunity_decisions"]["4h"]["entry_zone"]
    assert (
        result["opportunity_decisions"]["4h"]["historical_plan"]
        == payload["opportunity_decisions"]["4h"]
    )
    assert calls == [("btc-usdt-perp", "strategy_rule_version_changed")]
    async with manager.session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(key)
        assert row.payload_json == payload


@pytest.mark.asyncio
@pytest.mark.parametrize("cell_state", ["fresh", "stale"])
async def test_prior_scan_rule_is_demoted_before_refresh_is_queued(
    owned_api, monkeypatch, cell_state
):
    manager, app = owned_api
    monkeypatch.setattr(strategy, "db_manager", manager)
    now = datetime.now(UTC)
    cell = {
        "instrument_id": "btc-usdt-perp",
        "cache_state": cell_state,
        "qualified": True,
        "direction": "LONG",
        "source_snapshot_key": "old",
        "entry_zone": [99, 101],
        "stop_loss": 95,
        "take_profit_1": 110,
    }
    payload = {
        "instruments": ["btc-usdt-perp"],
        "matrix": [cell],
        "ranked": [cell],
        "cache_meta": {"input_snapshot_at": now.isoformat()},
    }
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=strategy_scan_cache_key(),
            page_type="strategy_scan",
            payload_json=payload,
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            data_ts=now,
            expires_at=now + timedelta(minutes=5),
        )
    received = []

    def ensure(value, *, force=False):
        received.append(value)
        return value

    monkeypatch.setattr(strategy, "ensure_scan_refresh", ensure)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/strategy/scan")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["matrix"][0]["cache_state"] == "stale"
    assert result["matrix"][0]["qualified"] is False
    assert result["matrix"][0]["direction"] == "LONG" and not result["ranked"]
    assert not result["matrix"][0]["entry_zone"]
    assert result["matrix"][0]["stop_loss"] is None
    assert result["matrix"][0]["take_profit_1"] is None
    assert received and received[0]["cache_meta"]["source"] == "stale_revalidating"
    async with manager.session() as session:
        row = await MarketRepository(session).get_page_snapshot_cache(strategy_scan_cache_key())
        assert row.payload_json == payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "version,expected",
    [
        ("legacy-cross-horizon-v2", "stale"),
        ("legacy-cross-horizon-v3-rr-only", "stale"),
        (UNIFIED_MODEL_VERSION, "fresh"),
    ],
)
async def test_background_index_distinguishes_historical_and_current_rule(
    owned_api, version, expected
):
    manager, _ = owned_api
    now = datetime.now(UTC)
    payload = _stub_snapshot(cache_state="fresh", payload_status="ready").payload_json
    payload.update(model_version=version, snapshot_key="published-4h", degraded_components=[])
    payload["opportunity_decisions"]["4h"].update(
        status="READY",
        permission="allow",
        side="LONG",
        confidence=90,
        entry_zone=[100, 101],
        invalidation_price=95,
        take_profit_1=110,
        horizon_target=120,
        first_risk_reward=2,
        risk_reward={"value": 2},
    )
    async with manager.writer_session() as session:
        await MarketRepository(session).upsert_page_snapshot_cache(
            cache_key=strategy_unified_cache_key("btc-usdt-perp"),
            page_type="strategy_unified",
            instrument_id="btc-usdt-perp",
            payload_json=payload,
            status="ready",
            cache_state="fresh",
            snapshot_at=now,
            data_ts=now,
            expires_at=now + timedelta(hours=1),
        )
    async with manager.session() as session:
        result = await OpportunityScanner(MarketRepository(session)).scan_published(
            ["btc-usdt-perp"], {"btc-usdt-perp": "BTC"}, timeframes=("4h",)
        )
    item = result.matrix[0]
    assert item.cache_state == expected
    assert item.direction == "LONG"
    assert item.qualified is (expected == "fresh")
    assert result.cache_meta["rule_version"] == SCAN_RULE_VERSION
    if expected == "stale":
        assert not result.ranked and not item.entry_zone and item.stop_loss is None
    else:
        assert len(result.ranked) == 1 and item.entry_zone
