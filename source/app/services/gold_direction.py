"""黄金市场方向合成（多空判断）— gold-allocation 页市场级结论。

与 ``build_gold_decisions``（用户 policy 驱动的配置/定投/加仓机器）正交：
方向判断是**市场层面**的结论，只需要 XAUT 日线视图 + 技术指标 + 衍生品
快照 + 宏观冲击标记，不依赖用户是否配置了 policy——因此即使页面处于
setup_required 状态也应当给出。

规则刻意保持可解释（无黑箱权重）：三个独立驱动各投一票（趋势 / 动量 /
衍生品），净票距决定方向与置信档；%B 极值与流动性冲击只做置信度封顶与
警示注记，不直接翻转方向。输入不足时如实返回 ``direction=None``（前端
渲染"数据积累中"）——AGENTS §九.1：冷缓存不是市场结论，禁止在无数据时
编造方向。

所有金额/价格仍由上游以 Decimal 承载；本模块只消费指标数值（float，
与 gold.py 既有指标计算口径一致），不触碰金额字段。
"""

from __future__ import annotations

import math
from typing import Any

DIRECTION_LABELS = {"LONG": "偏多", "SHORT": "偏空", "NEUTRAL": "中性观望"}

# 与 _gold_confirmations_passed（gold.py）保持同一组阈值——两处必须一致，
# 否则方向卡的确认清单与 dip_add 状态会互相矛盾。
CONFIRMATION_CHECKS: list[dict[str, Any]] = [
    {
        "key": "rsi_14",
        "label": "RSI14 超卖",
        "current_key": "rsi_14",
        "threshold": 40.0,
        "comparison": "lte",
        # UI3 量纲规范：非比率小数最多 4 位；display 由后端统一格式化，
        # 避免前端出现 -0.00479671 式长小数。
        "current_format": "{:.1f}",
        "threshold_format": "{:.0f}",
    },
    {
        "key": "boll_pct_b",
        "label": "布林 %B 贴近下轨",
        "current_key": "boll_pct_b",
        "threshold": 0.2,
        "comparison": "lte",
        "current_format": "{:.2f}",
        "threshold_format": "{:.2f}",
    },
    {
        "key": "ema20_distance",
        "label": "EMA20 偏离 ≤ −2%",
        "current_key": "ema20_distance",
        "threshold": -0.02,
        "comparison": "lte",
        # 比率按百分数展示（与 contract-ref 卡的 EMA20 距离口径一致）。
        "current_format": "{:.2f}%",
        "threshold_format": "{:.0f}%",
        "percent_scale": True,
    },
    {
        "key": "cci_20",
        "label": "CCI20 ≤ −80",
        "current_key": "cci_20",
        "threshold": -80.0,
        "comparison": "lte",
        "current_format": "{:.1f}",
        "threshold_format": "{:.0f}",
    },
    {
        "key": "volume_zscore",
        "label": "量能 Z ≥ 1.5（放量）",
        "current_key": "volume_zscore",
        "threshold": 1.5,
        "comparison": "gte",
        "current_format": "{:.2f}",
        "threshold_format": "{:.1f}",
    },
]


def _num(value: Any) -> float | None:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _vote_bull(detail: str) -> dict[str, Any]:
    return {"vote": "bull", "detail": detail}


def _vote_bear(detail: str) -> dict[str, Any]:
    return {"vote": "bear", "detail": detail}


def _vote_neutral(detail: str) -> dict[str, Any]:
    return {"vote": "neutral", "detail": detail}


def _vote_missing(detail: str) -> dict[str, Any]:
    return {"vote": "missing", "detail": detail}


def build_gold_market_direction(
    *,
    market_state: dict[str, Any],
    tech: dict[str, Any],
    derivatives: dict[str, Any],
    liquidity_shock: bool,
) -> dict[str, Any]:
    """从三个独立驱动合成 XAUT 多空方向（纯函数，可单测）。

    返回结构::

        {
          "direction": "LONG"|"SHORT"|"NEUTRAL"|None,
          "label": "偏多"|"偏空"|"中性观望"|None,
          "confidence": "high"|"medium"|"low"|None,
          "score": int,                # bull 票数 − bear 票数
          "reason_codes": [...],       # 机器可读依据
          "drivers": [ {name, vote, detail} × 3 ],
          "notes": [...],              # 置信度封顶/警示注记
          "missing": [...],            # 未就绪的关键输入
        }
    """
    price = _num(market_state.get("price"))
    ma50 = _num(market_state.get("sma_50"))
    sma200 = _num(market_state.get("sma_200"))
    rsi14 = _num(tech.get("rsi_14"))
    ema20_distance = _num(tech.get("ema20_distance"))
    boll_pct_b = _num(tech.get("boll_pct_b"))
    oi_change_4w = _num(derivatives.get("oi_change_4w"))
    funding_rate = _num(derivatives.get("funding_rate"))

    drivers: list[dict[str, Any]] = []
    reason_codes: list[str] = []
    notes: list[str] = []
    missing: list[str] = []

    # ── 驱动 1：趋势（均线排列）─────────────────────────────
    if price is None or ma50 is None:
        missing.append("MA50/最新价")
        drivers.append({"name": "趋势", **_vote_missing("均线或最新价未就绪")})
    elif sma200 is None:
        missing.append("MA200")
        drivers.append(
            {
                "name": "趋势",
                **_vote_missing(
                    f"价格{'高于' if price > ma50 else '低于'} MA50，但 MA200 未就绪，无法确认排列"
                ),
            }
        )
    elif price > ma50 > sma200:
        drivers.append(
            {"name": "趋势", **_vote_bull("价格站上 MA50，且 MA50 高于 MA200（多头排列）")}
        )
        reason_codes.append("TREND_BULLISH_MA_STACK")
    elif price < ma50 < sma200:
        drivers.append(
            {"name": "趋势", **_vote_bear("价格跌破 MA50，且 MA50 低于 MA200（空头排列）")}
        )
        reason_codes.append("TREND_BEARISH_MA_STACK")
    else:
        drivers.append({"name": "趋势", **_vote_neutral("均线缠绕，趋势排列未成形")})

    # ── 驱动 2：动量（RSI + EMA20 距离同向才投票）────────────
    if rsi14 is None or ema20_distance is None:
        missing.append("RSI/EMA20 偏离")
        drivers.append({"name": "动量", **_vote_missing("动量指标未就绪")})
    elif rsi14 >= 55 and ema20_distance > 0:
        drivers.append({"name": "动量", **_vote_bull(f"RSI14 {rsi14:.0f} 偏强且价格高于 EMA20")})
        reason_codes.append("MOMENTUM_BULLISH")
    elif rsi14 <= 45 and ema20_distance < 0:
        drivers.append({"name": "动量", **_vote_bear(f"RSI14 {rsi14:.0f} 偏弱且价格低于 EMA20")})
        reason_codes.append("MOMENTUM_BEARISH")
    else:
        drivers.append({"name": "动量", **_vote_neutral("动量中性，多空指标未同向")})

    # ── 驱动 3：衍生品持仓（OI 4 周变化 × 资金费率同向）──────
    if oi_change_4w is None or funding_rate is None:
        missing.append("衍生品持仓/资金费率")
        drivers.append({"name": "衍生品", **_vote_missing("衍生品快照未就绪")})
    elif oi_change_4w > 0 and funding_rate > 0:
        drivers.append(
            {"name": "衍生品", **_vote_bull("4 周持仓上升且资金费率为正（多头资金流入）")}
        )
        reason_codes.append("DERIVATIVES_BULLISH")
    elif oi_change_4w < 0 and funding_rate < 0:
        drivers.append(
            {"name": "衍生品", **_vote_bear("4 周持仓下降且资金费率为负（空头资金主导）")}
        )
        reason_codes.append("DERIVATIVES_BEARISH")
    else:
        drivers.append({"name": "衍生品", **_vote_neutral("持仓与资金费率方向不一致")})

    votes = [driver["vote"] for driver in drivers]
    score = sum(1 for vote in votes if vote == "bull") - sum(1 for vote in votes if vote == "bear")
    coverage = sum(1 for vote in votes if vote != "missing")

    # 数据不足：一个有效驱动都没有 → 不给方向（如实降级）。
    if coverage == 0:
        return {
            "direction": None,
            "label": None,
            "confidence": None,
            "score": 0,
            "reason_codes": [],
            "drivers": drivers,
            "notes": ["关键输入未就绪，方向判断暂不可用"],
            "missing": missing or ["市场数据"],
        }

    if score >= 2:
        direction = "LONG"
    elif score <= -2:
        direction = "SHORT"
    else:
        direction = "NEUTRAL"

    # 置信档：全驱动一致 → high；两票同向 → medium；其余 → low。
    if coverage == 3 and abs(score) >= 3:
        confidence = "high"
    elif abs(score) >= 2 and coverage >= 2:
        confidence = "medium"
    else:
        confidence = "low"

    # %B 极值：不翻转方向，只封顶置信度并出警示。
    if direction == "LONG" and boll_pct_b is not None and boll_pct_b >= 0.85:
        notes.append(f"布林 %B {boll_pct_b:.2f} 处于超买区，追多置信度下调")
        reason_codes.append("BOLL_OVERBOUGHT")
        if confidence == "high":
            confidence = "medium"
    if direction == "SHORT" and boll_pct_b is not None and boll_pct_b <= 0.15:
        notes.append(f"布林 %B {boll_pct_b:.2f} 处于超卖区，短线反弹风险上调")
        reason_codes.append("BOLL_OVERSOLD")
        if confidence == "high":
            confidence = "medium"

    if liquidity_shock:
        notes.append("宏观流动性冲击进行中，方向置信度下调（加仓门禁已阻断）")
        reason_codes.append("LIQUIDITY_SHOCK_RISK")
        if confidence == "high":
            confidence = "medium"
        elif confidence == "medium":
            confidence = "low"

    return {
        "direction": direction,
        "label": DIRECTION_LABELS[direction],
        "confidence": confidence,
        "score": score,
        "reason_codes": reason_codes,
        "drivers": drivers,
        "notes": notes,
        "missing": missing,
    }


def build_dip_confirmation_checks(
    *, market_state: dict[str, Any], tech: dict[str, Any]
) -> list[dict[str, Any]]:
    """把加仓 5 项确认从内部布尔展开为「当前值 vs 阈值」清单。

    阈值与 gold.py 的 ``_gold_confirmations_passed`` 完全一致（该函数的
    总数继续作为 dip_add 状态机输入；本清单只负责把"为什么在等"讲清楚，
    让 WAIT_DRAWDOWN / SETUP_FORMING 从死胡同变成可跟踪的差距展示）。
    """
    checks: list[dict[str, Any]] = []
    for spec in CONFIRMATION_CHECKS:
        current = _num(tech.get(spec["current_key"]))
        if current is None:
            current = _num(market_state.get(spec["current_key"]))
        threshold = float(spec["threshold"])
        percent_scale = bool(spec.get("percent_scale"))
        current_format = spec.get("current_format", "{:.2f}")
        threshold_format = spec.get("threshold_format", "{:.2f}")

        def _fmt(value: float, fmt: str = current_format, scale: bool = percent_scale) -> str:
            return fmt.format(value * 100 if scale else value)

        if current is None:
            passed = None
            display = "数据积累中"
        else:
            passed = current <= threshold if spec["comparison"] == "lte" else current >= threshold
            display = _fmt(current)
        sign = "≥" if spec["comparison"] == "gte" else "≤"
        checks.append(
            {
                "key": spec["key"],
                "label": spec["label"],
                "current": current,
                "threshold": threshold,
                "comparison": spec["comparison"],
                "passed": passed,
                "display": display,
                "threshold_display": f"{sign} {_fmt(threshold, threshold_format)}",
            }
        )
    return checks
