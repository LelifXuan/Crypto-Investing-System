"""Read-only directional overview of the existing derivatives evidence axes.

This is not an execution decision. Volatility, funding extremes and protection
cost affect risk, never cast a directional vote. Unconfirmed OI walls do not
become price support/resistance. No probability is inferred from agreement.
"""

from __future__ import annotations

from typing import Any, Mapping

from app.services.btc_derivatives.protection_state import COST_LABELS, COST_STATES, cost_state

OVERVIEW_VERSION = "btc_derivatives_overview.v1"


def build_derivatives_overview(
    analysis: Mapping[str, Any], *, snapshot_state: str
) -> dict[str, Any]:
    groups = analysis.get("evidence_groups") or {}
    blocks = {
        block.get("id"): block
        for block in analysis.get("inference_blocks", [])
        if isinstance(block, Mapping)
    }
    futures = groups.get("futures") or blocks.get("futures") or {}
    options = groups.get("options") or blocks.get("options") or {}
    levels = analysis.get("key_levels_axis") or {}
    option_axis = (
        analysis.get("options_direction")
        or (analysis.get("derivatives_axes") or {}).get("options_direction")
        or {}
    )
    # Structural codes only; never recover a trading signal by matching prose.
    future_codes = set(futures.get("signals") or [])
    option_codes = set(options.get("signals") or [])
    future_ready = (
        bool(
            future_codes
            & {
                "flat",
                "flat_oi_up",
                "flat_oi_down",
                "price_up_oi_up",
                "price_up_oi_down",
                "price_down_oi_up",
                "price_down_oi_down",
            }
        )
        and futures.get("tone") != "data_insufficient"
    )
    option_state = option_axis.get("state")
    if option_state is None:
        option_state = next(
            (
                state
                for code, state in (
                    ("call_skew_high", "UPSIDE_DEMAND"),
                    ("put_skew_high", "DOWNSIDE_PROTECTION"),
                    ("skew_neutral", "BALANCED"),
                )
                if code in option_codes
            ),
            "DATA_INSUFFICIENT",
        )
    option_ready = option_state in {
        "UPSIDE_DEMAND",
        "DOWNSIDE_PROTECTION",
        "BALANCED",
        "TERM_DIVERGENCE",
    }
    unavailable = snapshot_state == "data_insufficient"
    if unavailable:
        future_ready = option_ready = False

    votes: list[str] = []
    if future_ready:
        if "price_up_oi_up" in future_codes:
            votes.append("bullish")
        elif "price_down_oi_up" in future_codes:
            votes.append("bearish")
    if option_ready:
        if option_state == "UPSIDE_DEMAND":
            votes.append("bullish")
        elif option_state == "DOWNSIDE_PROTECTION":
            votes.append("bearish")
    # The wall axis may corroborate/conflict only after its own price check.
    if (
        not unavailable
        and levels.get("status") == "ok"
        and levels.get("confirmation") == "confirmed"
        and levels.get("bias") in {"bullish", "bearish"}
    ):
        votes.append(str(levels["bias"]))

    missing = []
    if not future_ready:
        missing.append("期货价仓变化待确认")
    if not option_ready:
        missing.append("期权方向待确认")
    partial = bool(missing)
    if unavailable or not (future_ready or option_ready):
        direction, label = "unknown", "方向待确认"
        headline = "方向证据不足"
    elif option_state == "TERM_DIVERGENCE" or len(set(votes)) > 1:
        direction, label = "mixed", "多空分歧"
        headline = "方向证据相互冲突"
    elif votes:
        direction = votes[0]
        label = "偏多" if direction == "bullish" else "偏空"
        headline = "多头证据占优" if direction == "bullish" else "空头证据占优"
        if partial:
            label += " · 证据不全"
    elif partial:
        direction, label = "unknown", "方向待确认"
        headline = "已有证据未指向多空，仍有输入缺口"
    else:
        direction, label = "neutral", "多空均衡"
        headline = "当前没有同向方向增量"

    cautions = []
    if future_ready and "price_down_oi_down" in future_codes:
        cautions.append("下跌降仓，追空面临去杠杆衰竭风险")
    if future_ready and "price_up_oi_down" in future_codes:
        cautions.append("上涨降仓，追多需关注回补衰竭")
    if "positive_hot" in future_codes:
        cautions.append("多头资金费率偏热，追多拥挤")
    elif "negative_hot" in future_codes:
        cautions.append("空头资金费率偏热，警惕反抽")
    if option_state == "TERM_DIVERGENCE" and option_ready:
        cautions.append("近远期限保护需求相反")
    cautions.extend(str(item) for item in analysis.get("conflicts", []) if item)
    if unavailable:
        cautions = []

    future_label = next(
        (
            label
            for code, label in (
                ("price_up_oi_up", "上涨增仓 · 偏多"),
                ("price_down_oi_up", "下跌增仓 · 偏空"),
                ("price_up_oi_down", "上涨降仓"),
                ("price_down_oi_down", "下跌降仓 · 去杠杆"),
                ("flat_oi_up", "横盘增仓 · 等待方向"),
                ("flat_oi_down", "横盘降仓 · 杠杆降温"),
                ("flat", "价仓变化有限"),
            )
            if code in future_codes
        ),
        "价仓变化数据不足",
    )
    option_label = {
        "UPSIDE_DEMAND": "上行需求偏高",
        "DOWNSIDE_PROTECTION": "下行保护需求偏高",
        "TERM_DIVERGENCE": "近远期限方向分化",
        "BALANCED": "方向需求均衡",
    }.get(option_state, "期权方向数据不足")
    level_ready = not unavailable and levels.get("status") == "ok"
    hedge_state = cost_state(analysis)
    hedge_ready = not unavailable and hedge_state in COST_STATES
    axes = [
        {
            "id": "futures",
            "title": "期货 / 永续",
            "conclusion": future_label if future_ready else "价仓变化数据不足",
            "available": future_ready,
        },
        {
            "id": "options",
            "title": "期权方向",
            "conclusion": option_label if option_ready else "期权方向数据不足",
            "available": option_ready,
        },
        {
            "id": "key_levels",
            "title": "关键价位",
            "conclusion": str(levels.get("status_label") or "价位确认待补齐")
            if level_ready
            else "价位确认待补齐",
            "available": level_ready,
        },
        {
            "id": "hedge_cost",
            "title": "波动与保护",
            "conclusion": COST_LABELS[hedge_state] if hedge_ready else "保护成本待更新",
            "available": hedge_ready,
        },
    ]

    return {
        "schema_version": OVERVIEW_VERSION,
        "direction": direction,
        "label": label,
        "headline": headline,
        "coverage": "unavailable"
        if not (future_ready or option_ready)
        else "partial"
        if partial
        else "complete",
        "missing": missing,
        "cautions": list(dict.fromkeys(cautions))[:3],
        "futures_available": future_ready,
        "options_available": option_ready,
        "option_direction": option_state if option_ready else "DATA_INSUFFICIENT",
        "axes": axes,
        "conditions": [
            {
                "direction": "bullish",
                "label": "转多关注",
                "text": "上涨增仓，且期权上行需求占优；反向价位信号消退。",
            },
            {
                "direction": "bearish",
                "label": "转空关注",
                "text": "下跌增仓，且期权下行保护需求占优；反向价位信号消退。",
            },
        ],
    }
