"""Gold workbench recommendations must respect available cash and UTC time."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_gold_policy_write import _payload as policy_payload
from test_gold_policy_write import gold_client as _gold_client
from test_gold_workbench import _client, _decisions

from app.api.v1.endpoints import gold

gold_client = _gold_client


def test_base_and_dip_cannot_spend_the_same_cash():
    result = _decisions(policy_overrides={"available_cash": Decimal("1000")})
    assert result["base_dca"]["status"] == "EXECUTE"
    assert result["dip_add"]["status"] == "BLOCKED_INSUFFICIENT_CASH"
    assert Decimal(result["dip_add"]["amount"]) == 0
    assert "INSUFFICIENT_CASH" in result["dip_add"]["reason_codes"]


def test_exact_combined_cash_boundary_allows_both():
    result = _decisions(policy_overrides={"available_cash": Decimal("1500")})
    assert result["base_dca"]["status"] == "EXECUTE"
    assert result["dip_add"]["status"] == "READY_FIXED_ADD"
    assert Decimal(result["total_recommended_amount"]) == Decimal("1500")


def test_already_executed_base_does_not_reserve_cash_again():
    result = _decisions(policy_overrides={"available_cash": Decimal("1000")}, executed_today=True)
    assert result["base_dca"]["status"] == "ALREADY_EXECUTED"
    assert result["dip_add"]["status"] == "READY_FIXED_ADD"


def test_fractional_cash_boundary_is_exact():
    result = _decisions(
        policy_overrides={
            "base_dca_amount": Decimal("0.1"),
            "fixed_dip_add_amount": Decimal("0.2"),
            "available_cash": Decimal("0.3"),
        }
    )
    assert result["base_dca"]["status"] == "EXECUTE"
    assert result["dip_add"]["status"] == "READY_FIXED_ADD"


def test_unconfirmed_cash_requires_verification_without_claiming_insufficiency():
    result = _decisions(policy_overrides={"available_cash": None})
    for block in (result["base_dca"], result["dip_add"]):
        assert block["status"] == "CASH_CHECK_REQUIRED"
        assert block["reason_codes"] == ["CASH_UNCONFIRMED"]
        assert Decimal(block["amount"]) == 0
        assert "核实" in block["action_now"]
    assert result["total_recommended_amount"] is None


def test_future_quote_cannot_authorize_either_purchase():
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    age = gold._gold_quote_age_seconds({"updated_at": future})
    assert age is None
    result = _decisions(quote_age_seconds=age)
    assert result["base_dca"]["status"] == "BLOCKED_STALE_QUOTE"
    assert result["dip_add"]["status"] == "BLOCKED_STALE_QUOTE"
    assert result["total_recommended_amount"] is None


def test_negative_age_is_not_considered_fresh():
    result = _decisions(quote_age_seconds=-1)
    assert result["base_dca"]["status"] == "BLOCKED_STALE_QUOTE"
    assert result["dip_add"]["status"] == "BLOCKED_STALE_QUOTE"


def test_utc_day_is_used_for_offset_timestamp(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 6, 9, 0, 1, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(gold, "datetime", FixedDatetime)
    age = gold._gold_quote_age_seconds({"updated_at": "2026-06-08T07:59:00+08:00"})
    assert age is not None and age > 86400


def test_weight_threshold_preserves_all_stored_decimal_digits():
    result = _decisions(
        policy_overrides={
            "portfolio_total": Decimal("99999999999999999999.999999999999999999"),
            "gold_current_value": Decimal("4999999999999999999.999999999999999999"),
            "target_min": Decimal("0.05"),
            "target_max": Decimal("0.15"),
        }
    )
    allocation = result["strategic_allocation"]
    assert allocation["allocation_state"] == "STRATEGIC_UNDERWEIGHT"
    assert Decimal(allocation["gap_amount"]) == Decimal("0.00000000000000000095")


@pytest.mark.asyncio
@pytest.mark.parametrize("future", [False, True])
async def test_policy_to_workbench_respects_budget_and_future_quote(
    gold_client, monkeypatch, future
):
    observed = datetime.now(UTC) + timedelta(hours=1) if future else datetime.now(UTC)
    market = {
        "price": 4000,
        "updated_at": observed.isoformat(),
        "drawdown_60d": -0.12,
        "volume_zscore": 2,
    }
    tech = {"rsi_14": 30, "boll_pct_b": 0.1, "ema20_distance": -0.03, "cci_20": -90}
    monkeypatch.setattr(gold, "_build_xaut_market_view", lambda candles: (market, tech))
    response = gold_client.post("/api/v1/gold/policy", json=policy_payload(available_cash=1000))
    assert response.status_code == 200
    response = gold_client.get("/api/v1/gold/workbench")
    assert response.status_code == 200
    payload = response.json()
    if future:
        assert payload["base_dca"]["status"] == "BLOCKED_STALE_QUOTE"
        assert payload["dip_add"]["status"] == "BLOCKED_STALE_QUOTE"
        assert payload["market_direction"]["direction"] is None
        assert all(
            row["freshness_state"] != "fresh"
            for row in payload["source_manifest"]
            if row["source_key"] in {"gold_spot_quote", "gold_observed_at"}
        )
    else:
        assert payload["base_dca"]["status"] == "EXECUTE"
        assert payload["dip_add"]["status"] == "BLOCKED_INSUFFICIENT_CASH"


@pytest.mark.asyncio
async def test_workbench_returns_full_policy_even_when_decision_amount_is_blocked(gold_client):
    expected = {
        "base_dca_amount": "500.123456789012345678",
        "fixed_dip_add_amount": "1000.123456789012345678",
        "cooldown_days": 37,
        "quote_max_age_seconds": 1234,
        "confirmations_required": 4,
        "drawdown_threshold": "0.12",
        "pause_base_when_overweight": True,
    }
    response = gold_client.post("/api/v1/gold/policy", json=policy_payload(**expected))
    assert response.status_code == 200
    response = gold_client.get("/api/v1/gold/workbench")
    assert response.status_code == 200
    payload = response.json()
    assert payload["base_dca"]["status"] == "BLOCKED_STALE_QUOTE"
    assert Decimal(payload["base_dca"]["amount"]) == 0
    for field, value in expected.items():
        assert payload["policy"][field] == value


@pytest.mark.asyncio
async def test_future_execution_events_never_crowd_out_known_history(gold_client):
    from app.core.db import db_manager
    from app.db.models.market import GoldExecutionEvent
    from app.services.gold_workbench import GoldPolicyRepository

    now = datetime.now(UTC)
    past_dip = now - timedelta(days=3)
    async with db_manager.writer_session() as session:
        session.add(
            GoldExecutionEvent(
                event_id="past-dip",
                tenant_id="local_tenant",
                user_id="local_user",
                idempotency_key="past-dip",
                event_type="DIP_ADD_EXECUTED",
                amount=Decimal(1),
                executed_at=past_dip,
                metadata_json={},
            )
        )
        for index in range(205):
            session.add(
                GoldExecutionEvent(
                    event_id=f"future-{index}",
                    tenant_id="local_tenant",
                    user_id="local_user",
                    idempotency_key=f"future-{index}",
                    event_type="BASE_DCA_EXECUTED" if index % 2 else "DIP_ADD_EXECUTED",
                    amount=Decimal(1),
                    executed_at=now + timedelta(days=1, seconds=index),
                    metadata_json={},
                )
            )
    async with db_manager.session() as session:
        state = await GoldPolicyRepository(session).execution_state("local_tenant", "local_user")
    assert state["executed_today"] is False
    assert state["last_dip_add_date"] == past_dip.date()


@pytest.mark.asyncio
async def test_many_base_events_do_not_hide_an_unexpired_dip_cooldown(gold_client, monkeypatch):
    from unittest.mock import AsyncMock

    from test_gold_macro_workbench_boundary import _macro

    from app.core.db import db_manager
    from app.db.models.market import GoldExecutionEvent

    now = datetime.now(UTC)
    last_dip = now - timedelta(days=202)
    market = {
        "price": 4000,
        "updated_at": now.isoformat(),
        "drawdown_60d": -0.12,
        "volume_zscore": 2,
    }
    tech = {"rsi_14": 30, "boll_pct_b": 0.1, "ema20_distance": -0.03, "cci_20": -90}
    monkeypatch.setattr(gold, "_macro_payload", AsyncMock(return_value=_macro(vix=20)))
    monkeypatch.setattr(gold, "_build_xaut_market_view", lambda candles: (market, tech))
    response = gold_client.post("/api/v1/gold/policy", json=policy_payload(cooldown_days=365))
    assert response.status_code == 200

    async with db_manager.writer_session() as session:
        for index in range(201):
            session.add(
                GoldExecutionEvent(
                    event_id=f"base-{index}",
                    tenant_id="local_tenant",
                    user_id="local_user",
                    idempotency_key=f"base-{index}",
                    event_type="BASE_DCA_EXECUTED",
                    amount=Decimal("500"),
                    executed_at=now - timedelta(days=index + 1),
                    metadata_json={},
                )
            )
        session.add(
            GoldExecutionEvent(
                event_id="older-dip",
                tenant_id="local_tenant",
                user_id="local_user",
                idempotency_key="older-dip",
                event_type="DIP_ADD_EXECUTED",
                amount=Decimal("1000"),
                executed_at=last_dip,
                metadata_json={},
            )
        )
    response = gold_client.get("/api/v1/gold/workbench")
    assert response.status_code == 200
    payload = response.json()
    assert payload["dip_add"]["status"] == "COOLDOWN"
    assert (
        payload["dip_add"]["cooldown_until"] == (last_dip.date() + timedelta(days=365)).isoformat()
    )
    assert payload["base_dca"]["status"] == "EXECUTE"
    assert Decimal(payload["total_recommended_amount"]) == Decimal("500")


@pytest.mark.asyncio
async def test_many_dip_events_do_not_hide_a_base_execution_today(gold_client, monkeypatch):
    from app.core.db import db_manager
    from app.db.models.market import GoldExecutionEvent
    from app.services import gold_workbench

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 5, 12, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(gold_workbench, "datetime", FixedDatetime)
    async with db_manager.writer_session() as session:
        for index in range(201):
            session.add(
                GoldExecutionEvent(
                    event_id=f"dip-{index}",
                    tenant_id="local_tenant",
                    user_id="local_user",
                    idempotency_key=f"dip-{index}",
                    event_type="DIP_ADD_EXECUTED",
                    amount=Decimal("1"),
                    executed_at=datetime(2026, 11, 5, 2, tzinfo=UTC),
                    metadata_json={},
                )
            )
        session.add(
            GoldExecutionEvent(
                event_id="today-base",
                tenant_id="local_tenant",
                user_id="local_user",
                idempotency_key="today-base",
                event_type="BASE_DCA_EXECUTED",
                amount=Decimal("1"),
                executed_at=datetime(2026, 11, 5, 1, tzinfo=UTC),
                metadata_json={},
            )
        )
    async with db_manager.session() as session:
        state = await gold_workbench.GoldPolicyRepository(session).execution_state(
            "local_tenant", "local_user"
        )
    assert state == {"executed_today": True, "last_dip_add_date": datetime(2026, 11, 5).date()}


def _candle(**overrides):
    values = {
        "ts_open": datetime(2026, 6, 8, tzinfo=UTC),
        "open": Decimal("9007199254740993.12345678"),
        "high": Decimal("9007199254740994.12345678"),
        "low": Decimal("9007199254740992.12345678"),
        "close": Decimal("9007199254740993.12345678"),
        "volume": Decimal("0.123456789012345678"),
        "source": "test-source",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(
    "field,value",
    [
        ("ts_open", datetime(2026, 6, 9, tzinfo=UTC)),
        ("open", Decimal("9007199254740993.12345679")),
        ("high", Decimal("9007199254740995.12345678")),
        ("low", Decimal("9007199254740991.12345678")),
        ("close", Decimal("9007199254740993.12345679")),
        ("volume", Decimal("0.123456789012345679")),
        ("source", "another-source"),
    ],
)
def test_chart_snapshot_changes_when_any_source_candle_field_changes(field, value):
    original = gold._gold_chart_snapshot_id([_candle()])
    assert original == gold._gold_chart_snapshot_id([_candle()])
    assert original != gold._gold_chart_snapshot_id([_candle(**{field: value})])


def test_chart_response_preserves_decimal_candle_values():
    candle = _candle()
    snapshot = gold._gold_chart_snapshot_id([candle])
    gold._gold_cache_chart(snapshot, [candle])
    try:
        with _client() as client:
            response = client.get(f"/api/v1/gold/workbench/charts/{snapshot}")
        assert response.status_code == 200
        row = response.json()["candles"][0]
        assert isinstance(row["close"], str)
        assert Decimal(row["close"]) == candle.close
        assert Decimal(row["volume"]) == candle.volume
        assert row["ts_open"].endswith("+00:00")
    finally:
        gold._gold_chart_cache.pop(snapshot, None)


# --- 2026-11-16 时间口径修复：日线预览 vs 实时报价的执行口径 -----------------
# XAUT 没有带可信时间戳的实时报价，凡仅靠日线决策窗口（今天/昨天 UTC 日）
# 放行的建议都是 daily_bar_preview，action 文案必须要求执行前核对实时报价；
# 不得把日线当成实时执行价（session-handoff-20261111.md 优先项 2）。


def test_bar_current_gates_daily_decision_with_preview_basis():
    result = _decisions(quote_age_seconds=999_999, quote_bar_current=True)
    assert result["base_dca"]["status"] == "EXECUTE"
    assert result["dip_add"]["status"] == "READY_FIXED_ADD"
    assert result["execution_price_basis"] == "daily_bar_preview"
    assert "核对实时报价" in result["base_dca"]["action_now"]
    assert "核对实时报价" in result["dip_add"]["action_now"]


def test_ttl_fresh_quote_marks_live_basis_without_preview_note():
    result = _decisions(quote_age_seconds=60)
    assert result["base_dca"]["status"] == "EXECUTE"
    assert result["execution_price_basis"] == "live_quote"
    assert "核对实时报价" not in result["base_dca"]["action_now"]
    assert "核对实时报价" not in result["dip_add"]["action_now"]


def test_stale_quote_without_bar_current_still_blocks_and_has_no_basis():
    result = _decisions(quote_age_seconds=999_999)
    assert result["base_dca"]["status"] == "BLOCKED_STALE_QUOTE"
    assert result["execution_price_basis"] is None
    assert "核对实时报价" not in result["base_dca"]["action_now"]


def test_bar_current_does_not_resurrect_blocked_actions():
    # 决策窗口只豁免报价陈旧一项；金额无效仍照常阻断，且不产生执行口径。
    result = _decisions(
        policy_overrides={"base_dca_amount": 0}, quote_age_seconds=999_999, quote_bar_current=True
    )
    assert result["base_dca"]["status"] == "BLOCKED_INVALID_AMOUNT"
    assert result["execution_price_basis"] == "daily_bar_preview"
    assert "核对实时报价" not in result["base_dca"]["action_now"]


@pytest.mark.asyncio
async def test_workbench_daily_bar_preview_and_stale_bar_endpoint_semantics(
    gold_client, monkeypatch
):
    """端到端：20 小时前的日线 → 预览建议；3 天前的日线 → 过期阻断。"""
    from unittest.mock import AsyncMock

    from test_gold_macro_workbench_boundary import _macro

    monkeypatch.setattr(gold, "_macro_payload", AsyncMock(return_value=_macro(vix=20)))
    response = gold_client.post("/api/v1/gold/policy", json=policy_payload(available_cash=25_000))
    assert response.status_code == 200

    for lag, want_status, want_basis in (
        (timedelta(hours=20), "EXECUTE", "daily_bar_preview"),
        (timedelta(days=3), "BLOCKED_STALE_QUOTE", None),
    ):
        observed = datetime.now(UTC) - lag
        market = {
            "price": 4000,
            "updated_at": observed.isoformat(),
            "drawdown_60d": -0.12,
            "volume_zscore": 2,
        }
        tech = {"rsi_14": 30, "boll_pct_b": 0.1, "ema20_distance": -0.03, "cci_20": -90}
        monkeypatch.setattr(
            gold,
            "_build_xaut_market_view",
            lambda candles, m=market, t=tech: (m, t),
        )
        response = gold_client.get("/api/v1/gold/workbench")
        assert response.status_code == 200
        payload = response.json()
        assert payload["base_dca"]["status"] == want_status
        assert payload["execution_price_basis"] == want_basis
        assert payload["snapshot"]["quote_freshness_basis"] == "daily_bar"
        assert payload["snapshot"]["quote_display_ttl_seconds"] == 86400
        # 年龄诚实：不再把任何日线伪造成 0 秒（allow 1s 处理耗时）。
        assert payload["snapshot"]["quote_age_seconds"] is not None
        assert payload["snapshot"]["quote_age_seconds"] >= lag.total_seconds() - 5
        if want_basis == "daily_bar_preview":
            assert "核对实时报价" in payload["base_dca"]["action_now"]
        if want_status == "BLOCKED_STALE_QUOTE":
            assert all(
                row["freshness_state"] != "fresh"
                for row in payload["source_manifest"]
                if row["source_key"] in {"gold_spot_quote", "gold_observed_at"}
            )
