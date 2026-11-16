"""Gold Workbench V5 response schema — aggregated page payload.

The gold-allocation page (gold_v5.js) consumes a single ``GoldWorkbenchRead``
payload instead of fanning out to V3/market-state/derivatives individually.
Most sub-blocks are intentionally loose ``dict[str, Any]`` so the endpoint
can forward service output without re-declaring every nested field; the
top-level shape is what the frontend contract depends on.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from app.schemas.gold_policy import GoldPolicyWriteRead


class GoldWorkbenchRead(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: str = "2.0.0"
    snapshot: dict[str, Any]
    policy: GoldPolicyWriteRead | None = None
    total_recommended_amount: str | None = None
    # 2026-11-16：执行参考价口径——live_quote = 观测年龄在 policy TTL 内；
    # daily_bar_preview = 仅靠日线决策窗口（今天/昨天），执行前需核对实时
    # 报价；None = 报价不可用。XAUT 当前只有日线来源，不存在 live_quote。
    execution_price_basis: str | None = None
    portfolio: dict[str, Any]
    strategic_allocation: dict[str, Any]
    base_dca: dict[str, Any]
    dip_add: dict[str, Any]
    market_scenarios: dict[str, Any]
    # 2026-10-11（黄金指引批）：市场级多空方向合成（direction/label/confidence/
    # score/drivers），不依赖用户 policy；None 表示输入未就绪（如实降级）。
    market_direction: dict[str, Any] | None = None
    technical_summary: dict[str, Any]
    derivatives: dict[str, Any]
    chart_series_or_chart_token: dict[str, Any]
    source_manifest: list[dict[str, Any]]
    refresh_state: str
