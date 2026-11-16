"""Macro absence or database failure must not appear as a clear gold gate."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import OperationalError
from test_gold_policy_write import _payload as policy_payload
from test_gold_policy_write import gold_client as _gold_client

from app.api.v1.endpoints import gold
from app.services.gold_macro_adapter import gold_liquidity_assessment

gold_client = _gold_client


def _macro(*, vix=30, stale=False, missing=False):
    observed = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    indicators = [
        {
            "indicator_key": "vix",
            "value_num": vix,
            "status": "stale_cache" if stale else "ok",
            "is_scored": True,
            "observation_ts": observed,
            "source_provider": "fred",
        },
        {
            "indicator_key": "dxy",
            "value_num": 106,
            "status": "ok",
            "is_scored": True,
            "observation_ts": observed,
            "source_provider": "fred",
        },
        {
            "indicator_key": "real_yield_5y",
            "value_num": 2.1,
            "status": "ok",
            "is_scored": True,
            "observation_ts": observed,
            "source_provider": "fred",
        },
    ]
    return {
        "status": "ready",
        "market_dxy": {
            "indicator_key": "dxy",
            "value_num": "106",
            "status": "ok",
            "observation_ts": observed,
            "source_provider": "sina_forex",
            "source_ref": "sina_forex:DINIW",
            "source_product": "DINIW",
        },
        "layers": [{"layer_key": "test", "indicators": indicators[:-1] if missing else indicators}],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "vix, stale, missing, expected_state, expected_dip",
    [
        (30, False, False, "shock", "BLOCKED_LIQUIDITY_SHOCK"),
        (20, False, False, "clear", "READY_FIXED_ADD"),
        (30, False, True, "unknown", "MACRO_CHECK_REQUIRED"),
        (30, True, False, "unknown", "MACRO_CHECK_REQUIRED"),
    ],
)
async def test_workbench_uses_only_available_macro_observations(
    gold_client, monkeypatch, vix, stale, missing, expected_state, expected_dip
):
    # Construct timestamps at execution time so collection in a long full
    # suite cannot make the supposedly fresh market sample expire.
    macro = _macro(vix=vix, stale=stale, missing=missing)
    monkeypatch.setattr(gold, "_macro_payload", AsyncMock(return_value=macro))
    observed = datetime.now(UTC).isoformat()
    market = {"price": 4000, "updated_at": observed, "drawdown_60d": -0.12, "volume_zscore": 2}
    tech = {"rsi_14": 30, "boll_pct_b": 0.1, "ema20_distance": -0.03, "cci_20": -90}
    monkeypatch.setattr(gold, "_build_xaut_market_view", lambda candles: (market, tech))
    assert gold_client.post("/api/v1/gold/policy", json=policy_payload()).status_code == 200
    response = gold_client.get("/api/v1/gold/workbench")
    assert response.status_code == 200
    payload = response.json()
    assert payload["market_scenarios"]["liquidity_state"] == expected_state
    assert payload["dip_add"]["status"] == expected_dip
    assert ("LIQUIDITY_SHOCK" in payload["market_scenarios"]["active_scenarios"]) == (
        expected_state == "shock"
    )


@pytest.mark.asyncio
async def test_macro_database_failure_is_not_silently_converted_to_empty(monkeypatch):
    error = OperationalError("read", {}, RuntimeError("database locked"))

    class FailingMacro:
        def __init__(self, repo):
            pass

        async def build_overview(self):
            raise error

    monkeypatch.setattr(gold, "MacroOverviewService", FailingMacro)
    with pytest.raises(OperationalError):
        await gold._macro_payload(object())


@pytest.mark.parametrize("age", [timedelta(days=5), timedelta(hours=-1)])
def test_liquidity_evidence_must_have_a_current_nonfuture_observation(age):
    macro = _macro()
    macro["layers"][0]["indicators"][0]["observation_ts"] = (datetime.now(UTC) - age).isoformat()
    assert gold_liquidity_assessment(macro)["state"] == "unknown"


def test_conflicting_current_macro_observations_do_not_form_a_gate():
    macro = _macro()
    duplicate = dict(macro["layers"][0]["indicators"][0], value_num=12)
    macro["layers"][0]["indicators"].append(duplicate)
    assert gold_liquidity_assessment(macro)["state"] == "unknown"


def test_trade_weighted_dollar_proxy_cannot_stand_in_for_dxy():
    macro = _macro()
    macro.pop("market_dxy")
    assert gold_liquidity_assessment(macro)["state"] == "unknown"


@pytest.mark.parametrize("change", ["stale", "wrong_source", "future"])
def test_dxy_quote_requires_its_real_source_and_freshness(change):
    macro = _macro()
    quote = macro["market_dxy"]
    if change == "stale":
        quote["observation_ts"] = (datetime.now(UTC) - timedelta(minutes=31)).isoformat()
    elif change == "future":
        quote["observation_ts"] = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    else:
        quote["source_ref"] = "fred:DTWEXBGS"
    assert gold_liquidity_assessment(macro)["state"] == "unknown"


@pytest.mark.asyncio
async def test_workbench_surfaces_database_failure_as_503(gold_client, monkeypatch):
    error = OperationalError("read", {}, RuntimeError("database locked"))

    class FailingMacro:
        def __init__(self, repo):
            pass

        async def build_overview(self):
            raise error

    assert gold_client.post("/api/v1/gold/policy", json=policy_payload()).status_code == 200
    monkeypatch.setattr(gold, "MacroOverviewService", FailingMacro)
    response = gold_client.get("/api/v1/gold/workbench")
    assert response.status_code == 503
    assert "宏观数据读取失败" in response.json()["detail"]
