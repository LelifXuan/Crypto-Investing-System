"""workspace job 降级保护回归（2026-11-28 追新批）。

`_compute_closure._compute` 的能力降级分支：当装配因 `series_bar_calendar_not_supported`
（如 OKX 原生日线混入 1Dutc 系列）降级时，若该视图已有发布头，降级结果（含两套
日界混排的行情）不得替换既有发布头——实测降级快照曾顶掉健康头，混相行情上屏。

两态断言（stub `_load_candles`/`_instrument_contract`/`evaluate_workspace`，
不触网、不真装配）：
- 有头 → HistoryAssemblyError("degraded_result_preserves_previous_publication")，
  evaluate_workspace 不得被调用；
- 无头 → 首次发布维持降级放行，evaluate_workspace 恰好调用一次。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_precompute import precompute_db as precompute_db

from app.api.v1.endpoints import trading_workspace as module
from app.services.trading_workspace.history_assembly import HistoryAssemblyError

INSTRUMENT_ID = "xqqq-usdt"
VIEW_KEY = f"{INSTRUMENT_ID}|daily|traditional_daily"


def _mixed_recent_rows() -> list[SimpleNamespace]:
    """近期混相日线（UTC 午夜锚点，确定性构造，覆盖一天中任意时刻）。

    - 00:00 合同根：昨日 00:00 起回溯 60 根（最新收盘 = 今日 00:00，fresh）；
    - 16:00 原生根：今日 16:00 起回溯 10 根——rows[-1] 恒为 16:00 原生根
      （now < 今日 16:00 时为 forming；否则为已收盘最新根），无论测试运行于
      一天中哪个时刻，`_structure_input` 的 rows[-1] 日历守卫都据它触发
      series_bar_calendar_not_supported。
    """
    now = datetime.now(UTC)
    utc_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = []
    for k in range(1, 61):  # 昨日起回溯 60 根 00:00 合同根
        rows.append(
            SimpleNamespace(
                instrument_id=INSTRUMENT_ID,
                timeframe="1d",
                ts_open=utc_midnight - timedelta(days=k),
                open=100,
                high=110,
                low=90,
                close=105,
                volume=1,
                source="okx:history-candles",
                created_at=now,
                closed_confirmed_at=None,
            )
        )
    for k in range(0, 10):  # 今日 16:00 起回溯 10 根 16:00 原生根
        rows.append(
            SimpleNamespace(
                instrument_id=INSTRUMENT_ID,
                timeframe="1d",
                ts_open=utc_midnight + timedelta(hours=16) - timedelta(days=k),
                open=100,
                high=110,
                low=90,
                close=105,
                volume=1,
                source="okx:history-candles",
                created_at=now,
                closed_confirmed_at=None,
            )
        )
    rows.sort(key=lambda row: row.ts_open)
    return rows


def _stub_instrument() -> SimpleNamespace:
    return SimpleNamespace(
        instrument_id=INSTRUMENT_ID,
        asset="XQQQ",
        quote_currency="USDT",
        settle_ccy="USDT",
        venue="OKX",
        product="spot",
        calendar_id="crypto-24x7",
        market="traditional",
    )


def _closure(monkeypatch, *, head_exists: bool, evaluate_calls: list[int]):
    async def stub_rows(*_a, **_k):
        return _mixed_recent_rows()

    async def stub_contract(*_a, **_k):
        return _stub_instrument()

    monkeypatch.setattr(module, "_load_candles", stub_rows)
    monkeypatch.setattr(module, "_instrument_contract", stub_contract)

    def stub_evaluate(**_kwargs):
        evaluate_calls.append(1)
        return "degraded-result"

    monkeypatch.setattr(module, "evaluate_workspace", stub_evaluate)
    return module._compute_closure(
        instrument_id=INSTRUMENT_ID,
        market="traditional",
        horizon="daily",
        interval="1d",
        limit=240,
        profile=SimpleNamespace(profile_id="traditional_daily"),
    )


@pytest.mark.asyncio
async def test_calendar_conflict_degrade_does_not_replace_head(precompute_db, monkeypatch):
    """有头时日历冲突的降级结果必须被拒绝（保旧头），且不进 evaluate_workspace。"""
    from sqlalchemy import text as _text

    from app.core.db import db_manager
    from app.services.trading_workspace.publication import PublicationStore

    await PublicationStore(database=db_manager).ensure_schema()

    seed_body = json.dumps(
        {
            "snapshot_id": "seed-snap",
            "structure_source": "swing_bridge",
            "availability": "ready",
            "gaps": [],
        }
    )
    async with db_manager.session() as session:
        await session.execute(
            _text(
                "INSERT INTO tw_publication (pub_id, view_key, snapshot_id, input_version,"
                " input_sequence, contract_version, body_json, body_sha256, identity_json,"
                " identity_sha256, created_at) VALUES"
                " ('seed-pub', :vk, 'seed-snap', 'seed:guard:1', 1,"
                " 'trading-workspace-contract-v1', :body, 'seedsha', '[]', 'seedidsha',"
                " '2026-11-28T00:00:00Z')"
            ),
            {"vk": VIEW_KEY, "body": seed_body},
        )
        await session.execute(
            _text(
                "INSERT INTO tw_publish_head (view_key, pub_id, seq, input_version, "
                "input_sequence, published_at) VALUES "
                "(:vk, 'seed-pub', 1, 'seed:guard:1', 1, '2026-11-28T00:00:00Z')"
            ),
            {"vk": VIEW_KEY},
        )
    evaluate_calls: list[int] = []
    closure = _closure(monkeypatch, head_exists=True, evaluate_calls=evaluate_calls)
    with pytest.raises(HistoryAssemblyError) as exc_info:
        await closure()
    assert exc_info.value.code == "degraded_result_preserves_previous_publication"
    assert evaluate_calls == [], "降级结果被拒后不得再走 evaluate_workspace"


@pytest.mark.asyncio
async def test_calendar_conflict_degrade_publishes_when_no_head(precompute_db, monkeypatch):
    """无头（首次发布）时维持降级放行：evaluate_workspace 恰好一次并返回其结果。"""
    from app.core.db import db_manager
    from app.services.trading_workspace.publication import PublicationStore

    await PublicationStore(database=db_manager).ensure_schema()
    evaluate_calls: list[int] = []
    closure = _closure(monkeypatch, head_exists=False, evaluate_calls=evaluate_calls)
    result = await closure()
    assert evaluate_calls == [1]
    assert result.result == "degraded-result"
