"""UI3-STATE-001 regression guards: missing data must never read as a conclusion.

衍生品期货分支: price_oi_state 不可识别时必须输出 DATA_INSUFFICIENT 语义,
禁止落入「已分析后的中性结论」（对齐期权分支既有守卫）。
监控页: 删除顶部计数后仍不能在正文补中性分数，也不能把缺时间补成当前时间。
"""

from __future__ import annotations

from pathlib import Path

from app.services.btc_derivatives.market_state_engine import build_market_state

ROOT = Path(__file__).resolve().parents[1]
MONITORING_JS = (ROOT / "app/static/pages/monitoring.js").read_text(encoding="utf-8")


def _futures_block(price_oi_state: str | None) -> dict:
    result = build_market_state(
        price_oi_state=price_oi_state,  # type: ignore[arg-type]
        funding_state="neutral",
        iv_state="iv_neutral",
        skew_state="data_insufficient",
        wall_movement={"call_wall": "data_insufficient", "put_wall": "data_insufficient"},
        max_pain_movement="data_insufficient",
        data_quality_status="stale",
    )
    return next(block for block in result["inference_blocks"] if block["id"] == "futures")


def test_derivatives_missing_data_guard() -> None:
    """price_oi_state 缺失/未知时期货分支输出数据不足,而非中性分析结论。"""
    for missing_state in ("data_insufficient", None, ""):
        block = _futures_block(missing_state)
        assert "数据不足" in block["conclusion"], (
            f"price_oi_state={missing_state!r}: futures conclusion must say 数据不足, "
            f"got {block['conclusion']!r}"
        )
        assert block["tone"] == "data_insufficient"
        # 缺失数据不得产生共振/敞口建议类分析性表述
        assert "共振" not in block["implication"]
        assert "不宜上调" not in block["conclusion"] + block["implication"]
        # 主轴缺失时不得输出高置信度（单信号有效最多 medium）
        assert block["confidence"] != "high"


def test_derivatives_recognized_states_keep_analytical_conclusion() -> None:
    """合法 price_oi_state（含无方向增量的横盘态）保留既有分析结论,不被误伤。"""
    block = _futures_block("price_up_oi_up")
    assert block["tone"] != "data_insufficient"
    assert "数据不足" not in block["conclusion"]

    neutral_block = _futures_block("flat")
    assert neutral_block["conclusion"] == "杠杆资金暂未形成清晰方向"
    assert neutral_block["tone"] == "neutral"


def test_derivatives_options_branch_guard_still_intact() -> None:
    """期权分支既有 DATA_INSUFFICIENT 守卫不回退。"""
    result = build_market_state(
        price_oi_state="flat",
        funding_state="neutral",
        iv_state="iv_neutral",
        skew_state="data_insufficient",
        wall_movement={"call_wall": "stable", "put_wall": "stable"},
        max_pain_movement="stable",
        data_quality_status="stale",
        options_direction={"state": "DATA_INSUFFICIENT", "primary_reason": "样本不足"},
    )
    options_block = next(block for block in result["inference_blocks"] if block["id"] == "options")
    assert "数据不足" in options_block["conclusion"]
    assert options_block["tone"] == "data_insufficient"


def test_monitoring_missing_data_display_after_header_removal() -> None:
    """No removed counter or fabricated score/time can return through the footer."""
    assert 'class="monitoring-topbar-item' not in MONITORING_JS
    assert "technicalCount" not in MONITORING_JS
    # Missing macro evidence stays unavailable in its owning panel.
    assert "const score = actualMacroScore(macro);" in MONITORING_JS
    assert "score === null ? DASH : formatNumber(score, 0)" in MONITORING_JS
    assert "score === null && !actualRegime && !layers.length" in MONITORING_JS
    footer = MONITORING_JS[
        MONITORING_JS.index("function renderBottomBar") : MONITORING_JS.index(
            "function renderLayerChip"
        )
    ]
    assert "Number.isFinite(stamp)" in footer
    assert "Date.now" not in footer
    assert "宏观待补" not in MONITORING_JS
    assert "宏观数据覆盖" not in MONITORING_JS
    # 历史回归形态（无守卫直接输出计数）不得重新出现
    assert "<strong>${technicalCount} 项</strong>" not in MONITORING_JS
    assert "<strong>${missing} 项</strong>" not in MONITORING_JS
