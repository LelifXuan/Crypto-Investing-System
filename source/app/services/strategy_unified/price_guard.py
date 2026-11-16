"""Live mark-price guard for served unified strategy payloads.

从 ``app/api/v1/endpoints/strategy.py`` 迁出（2026-10-11, E9）：后台重建
任务（rebuild_job）与请求读路径需要同一套价格新鲜度裁决，服务层是唯一
不产生 handler→service 反向依赖的位置。端点模块按原名 re-export，历史
导入方（含测试）不受影响。

语义（与迁出前一致）：
- 拿不到实时价 / 价格超过 60 秒 → 整份 payload 降级为 no_trade 观望，
  等待重新推演，绝不把旧价位当可执行计划。
- 价格新鲜但穿过了计划价位 → 结构性作废（reconcile_cached_strategy）；
  重建会复现同一几何，所以调用方必须丢弃 invalidated 标志、不得承诺重算
  （见 test_strategy_unified_read_enqueue_policy）。
"""

from __future__ import annotations

import logging
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from app.repositories.market_repository import MarketRepository
from app.services.market import MarketService
from app.services.strategy_unified.trade_decision import reconcile_cached_strategy

logger = logging.getLogger(__name__)
PRICE_VALIDITY_SECONDS = 60


def _block_cached_strategy_for_price(
    payload: dict[str, object], *, status: str, message: str
) -> dict[str, object]:
    # Only project an availability restriction onto the response. Nested
    # plans may still be referenced by the published snapshot's ORM object.
    payload = deepcopy(payload)
    payload["price_freshness"] = status.lower()
    payload["price_valid_until"] = None
    payload["recompute_status"] = "enqueued"
    state = payload.setdefault("unified_state", {})
    if isinstance(state, dict):
        state.update(
            {
                "permission": "no_trade",
                "position_cap": "no_trade",
                "instruction": message,
            }
        )
    decision = payload.get("trade_decision")
    if isinstance(decision, dict):
        decision.update(
            {
                "status": status,
                "permission": "no_trade",
                "order_type": "NONE",
                "order_status": status,
                "recommended_leverage": 0.0,
                "max_leverage": 0.0,
                "levels_active": False,
                "primary_reason": {"code": status, "message": message},
            }
        )
    opportunities = payload.get("opportunity_decisions")
    if isinstance(opportunities, dict):
        for opportunity in opportunities.values():
            if not isinstance(opportunity, dict):
                continue
            opportunity.update(
                {
                    "status": status,
                    "permission": "observe",
                    "order_type": "NONE",
                    "order_status": status,
                    "levels_active": False,
                    "entry_zone": [],
                    "invalidation_price": None,
                    "take_profit_1": None,
                    "horizon_target": None,
                    "expected_move_pct": None,
                    "stop_distance_pct": None,
                    "first_risk_reward": None,
                    "risk_reward": {"value": None, "passed": False},
                    "recommended_leverage": 0,
                    "planned_leverage": 0,
                    "max_leverage": 0,
                    "primary_reason": {"code": status, "message": message},
                }
            )
    for plan in payload.get("trade_plans") or []:
        if not isinstance(plan, dict):
            continue
        plan.update(
            {
                "permission": "no_trade",
                "order_type": "NONE",
                "order_status": status,
                "recommended_leverage": 0.0,
                "max_leverage": 0.0,
                "levels_active": False,
            }
        )
    return payload


async def _guard_cached_strategy(
    repository: MarketRepository,
    instrument_id: str,
    payload: dict[str, object],
) -> tuple[dict[str, object], bool]:
    """Reconcile an otherwise valid page cache with the freshest mark price."""
    service = MarketService(repository)
    try:
        try:
            # The request owns a read session, not the SQLite writer gate.
            # Fetch a live quote when needed, but never persist it here.
            mark = await service.get_best_mark(instrument_id, prefer_live=True, persist_live=False)
        finally:
            # A fallback provider request can open pooled direct/proxy clients.
            await service.gate_client.aclose()
    except Exception as exc:
        logger.warning("strategy_price_guard_unavailable: %s", exc)
        return (
            _block_cached_strategy_for_price(
                payload,
                status="PRICE_UNAVAILABLE",
                message="无法取得实时价格，旧策略已暂停执行并等待重新推演。",
            ),
            False,
        )
    if mark is None:
        return (
            _block_cached_strategy_for_price(
                payload,
                status="PRICE_UNAVAILABLE",
                message="实时价格不可用，旧策略已暂停执行并等待重新推演。",
            ),
            False,
        )
    try:
        price = Decimal(str(mark.mark_price))
        ts = mark.ts_event
        if not price.is_finite() or price <= 0 or not isinstance(ts, datetime):
            raise ValueError("invalid quote")
        ts = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
        age = (datetime.now(timezone.utc) - ts).total_seconds()
    except (AttributeError, InvalidOperation, TypeError, ValueError):
        return (
            _block_cached_strategy_for_price(
                payload,
                status="PRICE_UNAVAILABLE",
                message="实时价格或时间无效，旧策略已暂停执行。",
            ),
            False,
        )
    if age < 0:
        return (
            _block_cached_strategy_for_price(
                payload,
                status="PRICE_UNAVAILABLE",
                message="实时价格时间处于未来，旧策略已暂停执行。",
            ),
            False,
        )
    age_seconds = int(age)
    if age > PRICE_VALIDITY_SECONDS:
        blocked = _block_cached_strategy_for_price(
            payload,
            status="PRICE_STALE",
            message="实时价格超过 60 秒未更新，暂停执行并等待重新推演。",
        )
        blocked["price_as_of"] = ts.isoformat()
        blocked["price_source"] = str(mark.source or "market_mark")
        blocked["price_age_seconds"] = age_seconds
        return (
            blocked,
            False,
        )
    guarded, invalidated = reconcile_cached_strategy(
        payload,
        latest_price=mark.mark_price,
        price_as_of=ts.isoformat(),
        price_source=str(mark.source or "market_mark"),
    )
    guarded["price_freshness"] = "fresh"
    guarded["price_age_seconds"] = age_seconds
    guarded["price_valid_until"] = (ts + timedelta(seconds=PRICE_VALIDITY_SECONDS)).isoformat()
    return guarded, invalidated
