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
from datetime import datetime, timezone

from app.repositories.market_repository import MarketRepository
from app.services.market import MarketService
from app.services.strategy_unified.trade_decision import reconcile_cached_strategy

logger = logging.getLogger(__name__)


def _block_cached_strategy_for_price(
    payload: dict[str, object], *, status: str, message: str
) -> dict[str, object]:
    payload["price_freshness"] = status.lower()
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
    try:
        mark = await MarketService(repository).get_best_mark(instrument_id, prefer_live=True)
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
    ts = mark.ts_event
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    age_seconds = max(0, int((datetime.now(timezone.utc) - ts).total_seconds()))
    if age_seconds > 60:
        payload["price_as_of"] = ts.isoformat()
        payload["price_source"] = str(mark.source or "market_mark")
        payload["price_age_seconds"] = age_seconds
        return (
            _block_cached_strategy_for_price(
                payload,
                status="PRICE_STALE",
                message="实时价格超过 60 秒未更新，暂停执行并等待重新推演。",
            ),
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
    return guarded, invalidated
