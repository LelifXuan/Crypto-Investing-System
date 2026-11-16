from __future__ import annotations

from app.schemas.market import MonitoringDashboardRead
from app.services.monitoring_dashboard import MonitoringDashboardService
from app.services.terminal_summary_engine import (
    StructureSummaryAdapter,
    TerminalSummaryEngine,
)


def test_structure_module_surfaces_range_substate_when_transition_regime_carries_pivot_signal() -> (
    None
):
    """When the upstream regime is 'transition' but the swing / pivot
    pipeline already produced a range_state (upward / downward / neutral),
    surface the range sub-classification instead of the generic '结构切换'.
    Range with directional bias is itself a verdict."""
    summary = StructureSummaryAdapter().summarize(
        {
            "regime": "transition",
            "bias": "neutral",
            "score": 0.05,
            "overall": {
                "range_state": "UPWARD_RANGE",
                "range_label": "上行震荡",
            },
        }
    )
    assert summary.state == "上行震荡"
    assert "摆动高点" in summary.reason


def test_structure_module_falls_back_to_transition_when_no_range_substate() -> None:
    """Without an upstream range_state the module keeps the legacy
    '结构切换' verdict so we never silently invent a sub-direction."""
    summary = StructureSummaryAdapter().summarize(
        {"regime": "transition", "bias": "neutral", "score": 0.0}
    )
    assert summary.state == "结构切换"


def test_terminal_summary_contains_required_contract() -> None:
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 43,
            "score_band": "温和偏紧",
            "data_completeness": {"effective_count": 37, "total_count": 41},
        },
        technical_observations=[
            {
                "indicator_key": "ema_20",
                "value_num": 100,
                "signal_state": "bearish",
                "signal_label": "EMA20压制",
            },
            {
                "indicator_key": "ema_50",
                "value_num": 105,
                "signal_state": "bearish",
                "signal_label": "EMA50压制",
            },
            {
                "indicator_key": "rsi_14",
                "value_num": 25,
                "signal_state": "risk_cold",
                "signal_label": "超卖修复",
            },
            {
                "indicator_key": "adx_14",
                "value_num": 29,
                "signal_state": "neutral",
                "signal_label": "趋势成形",
            },
        ],
    )

    assert set(
        [
            "regime",
            "bias",
            "confidence",
            "headline",
            "module_scores",
            "main_conflict",
            "strategy_implication",
            "watch_points",
            "bullish_reversal_conditions",
            "bearish_continuation_conditions",
            "evidence",
        ]
    ).issubset(summary)
    assert set(
        ["macro", "technical_trend", "momentum_volume", "volatility", "structure", "event_risk"]
    ).issubset(summary["module_scores"])
    assert summary["watch_points"]
    assert "开仓" not in summary["strategy_implication"]


def test_rsi_oversold_is_execution_risk_not_bullish() -> None:
    summary = TerminalSummaryEngine().build(
        technical_observations=[
            {
                "indicator_key": "rsi_14",
                "value_num": 24,
                "signal_state": "risk_cold",
                "signal_label": "超卖修复",
            },
        ],
    )

    momentum = summary["module_scores"]["momentum_volume"]
    assert momentum["impact"] != "bullish"
    assert momentum["evidence"][0]["impact"] == "execution_risk"


def test_volatility_does_not_become_directional() -> None:
    summary = TerminalSummaryEngine().build(
        technical_observations=[
            {
                "indicator_key": "bbands",
                "value_num": 100,
                "signal_state": "volatility_breakout_down",
                "tone": "event",
            },
            {
                "indicator_key": "adx_14",
                "value_num": 31,
                "signal_state": "neutral",
                "signal_label": "方向待确认",
            },
        ],
    )

    volatility = summary["module_scores"]["volatility"]
    assert volatility["impact"] in {"neutral", "execution_risk", "unknown"}
    assert volatility["impact"] not in {"bullish", "bearish"}


def test_macro_missing_data_degrades_confidence_without_zero_bearish() -> None:
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 50,
            "score_band": "宏观中性",
            "data_completeness": {"effective_count": 1, "total_count": 10},
        },
    )

    macro = summary["module_scores"]["macro"]
    assert macro["score"] == 50
    assert macro["confidence"] <= 0.42
    assert macro["impact"] == "neutral"


def test_monitoring_dashboard_schema_accepts_terminal_summary() -> None:
    summary = TerminalSummaryEngine().build()
    payload = MonitoringDashboardRead.model_validate(
        {
            "instrument_id": "btc-usdt-perp",
            "timeframe": "1d",
            "terminal_summary": summary,
            "status": "ready",
        }
    )

    assert payload.terminal_summary is not None
    assert payload.terminal_summary["module_scores"]["macro"]


def test_monitoring_service_builds_terminal_summary_from_partial_payload() -> None:
    summary = MonitoringDashboardService._terminal_summary_payload(
        None,
        [{"indicator_key": "ema_20", "signal_state": "bearish", "value_num": 100}],
    )

    assert summary["module_scores"]["technical_trend"]["score"] < 50
    assert summary["module_scores"]["macro"]["score"] is None
    assert summary["module_scores"]["macro"]["impact"] == "unknown"


def test_terminal_summary_detects_ema_bearish_stack_from_snapshot() -> None:
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 43,
            "score_band": "温和偏紧",
            "data_completeness": {"effective_count": 37, "total_count": 41},
        },
        technical_observations=[
            {"indicator_key": "ema_20", "value_num": 95, "value_json": {"close": 90}},
            {"indicator_key": "ema_50", "value_num": 100, "value_json": {"close": 90}},
            {"indicator_key": "ema_200", "value_num": 110, "value_json": {"close": 90}},
            {"indicator_key": "rsi_14", "value_num": 38},
            {"indicator_key": "macd_hist", "value_num": -4},
        ],
    )

    trend = summary["module_scores"]["technical_trend"]
    assert trend["score"] < 42
    assert trend["impact"] in {"bearish", "mild_bearish"}
    assert summary["regime"] != "中性震荡"


def test_terminal_summary_detects_ema_bullish_stack_from_snapshot() -> None:
    summary = TerminalSummaryEngine().build(
        technical_observations=[
            {"indicator_key": "ema_20", "value_num": 105, "value_json": {"close": 112}},
            {"indicator_key": "ema_50", "value_num": 100, "value_json": {"close": 112}},
            {"indicator_key": "ema_200", "value_num": 92, "value_json": {"close": 112}},
            {"indicator_key": "rsi_14", "value_num": 64},
        ],
    )

    trend = summary["module_scores"]["technical_trend"]
    assert trend["score"] > 58
    assert trend["impact"] in {"bullish", "mild_bullish"}


def test_terminal_summary_rebuild_ignores_cached_neutral_payload() -> None:
    summary = MonitoringDashboardService._terminal_summary_payload(
        {"total_score": 43, "data_completeness": {"effective_count": 37, "total_count": 41}},
        [
            {"indicator_key": "ema_20", "value_num": 95, "value_json": {"close": 90}},
            {"indicator_key": "ema_50", "value_num": 100, "value_json": {"close": 90}},
            {"indicator_key": "ema_200", "value_num": 110, "value_json": {"close": 90}},
        ],
    )

    assert summary["module_scores"]["technical_trend"]["score"] < 42


def test_terminal_summary_uses_btc_daily_context_after_sharp_drop() -> None:
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 43,
            "score_band": "温和偏紧",
            "data_completeness": {"effective_count": 37, "total_count": 41},
        },
        technical_observations=[
            {
                "indicator_key": "ema_20",
                "value_num": 98000,
                "instrument_id": "btc-usdt-perp",
                "timeframe": "1d",
                "value_json": {
                    "close": 92000,
                    "previous_close": 96500,
                    "close_change_pct": -4.66,
                },
            },
            {"indicator_key": "ema_50", "value_num": 101000, "value_json": {"close": 92000}},
            {"indicator_key": "ema_200", "value_num": 108000, "value_json": {"close": 92000}},
            {"indicator_key": "vwap_50", "value_num": 97000, "value_json": {"close": 92000}},
            {"indicator_key": "rsi_14", "value_num": 31},
            {"indicator_key": "macd_hist", "value_num": -350},
            {"indicator_key": "adx_14", "value_num": 28},
            {"indicator_key": "plus_di", "value_num": 16},
            {"indicator_key": "minus_di", "value_num": 31},
        ],
    )

    joined_text = " ".join(
        [
            summary["headline"],
            summary["strategy_implication"],
            *summary["watch_points"],
        ]
    )
    assert "BTC 日线" in joined_text
    assert "刚经历急跌" in joined_text
    assert "低位追空" in joined_text
    assert "反弹" in joined_text
    assert "右侧开多" in joined_text
    assert summary["module_scores"]["technical_trend"]["score"] < 42


def test_terminal_summary_vwap_spread_does_not_override_price_below_vwap() -> None:
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 50,
            "score_band": "宏观中性",
            "data_completeness": {"effective_count": 0, "total_count": 41},
        },
        technical_observations=[
            {"indicator_key": "ema_20", "value_num": 74072, "value_json": {"close": 67063}},
            {"indicator_key": "ema_50", "value_num": 75294, "value_json": {"close": 67063}},
            {"indicator_key": "ema_200", "value_num": 80577, "value_json": {"close": 67063}},
            {"indicator_key": "vwap_50", "value_num": 76817, "value_json": {"close": 67063}},
            {"indicator_key": "vwap_100", "value_num": 72507, "value_json": {"close": 67063}},
            {"indicator_key": "vwap_spread_pct", "value_num": 5.94, "value_json": {"close": 67063}},
            {"indicator_key": "rsi_14", "value_num": 23.15},
            {"indicator_key": "macd_hist", "value_num": -1031},
            {"indicator_key": "adx_14", "value_num": 33.5},
            {"indicator_key": "plus_di", "value_num": 7.9},
            {"indicator_key": "minus_di", "value_num": 41.4},
        ],
    )

    trend = summary["module_scores"]["technical_trend"]
    assert trend["score"] < 42
    assert trend["impact"] in {"bearish", "mild_bearish"}
    assert summary["regime"] in {"偏空震荡", "弱势震荡", "弱势下行", "空头加速"}
    assert summary["bias"] == "偏空"
    assert "VWAP压制" in trend["reason"]


def test_terminal_summary_bearish_daily_headline_is_business_facing() -> None:
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 43,
            "score_band": "温和偏紧",
            "data_completeness": {"effective_count": 37, "total_count": 41},
        },
        technical_observations=[
            {"indicator_key": "ema_20", "value_num": 74072, "value_json": {"close": 66899}},
            {"indicator_key": "ema_50", "value_num": 75294, "value_json": {"close": 66899}},
            {"indicator_key": "ema_200", "value_num": 80577, "value_json": {"close": 66899}},
            {"indicator_key": "vwap_50", "value_num": 76817, "value_json": {"close": 66899}},
            {"indicator_key": "vwap_100", "value_num": 72507, "value_json": {"close": 66899}},
            {"indicator_key": "rsi_14", "value_num": 23.15},
            {"indicator_key": "macd_hist", "value_num": -1031},
            {"indicator_key": "adx_14", "value_num": 33.5},
            {"indicator_key": "plus_di", "value_num": 7.9},
            {"indicator_key": "minus_di", "value_num": 41.4},
        ],
    )

    assert "孤立指标投票" not in summary["headline"]
    assert "趋势连续性评估" not in summary["headline"]
    assert "VWAP" in summary["headline"]
    assert "追空质量取决于" not in summary["headline"]


# ---------------------------------------------------------------------------
# decision_brief tests (V1.5)
# ---------------------------------------------------------------------------


def test_decision_brief_has_required_rows() -> None:
    """T09: market_situation is always present; mtf_breakdown is present
    only when timeframes disagree; key_risk is always present. The old
    trading_guidance + risk_invalidation pair has been removed because
    the overview is supposed to be a summary layer, not a re-render of
    the strategy page.
    """
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {"direction": "bearish", "state": "pressure"},
            "divergence_summary": {"overall": {"tone": "bearish"}},
        },
        strategy_bundle={
            "decision": {
                "strategy_state": "blocked",
                "strategy_permission": "等待确认",
                "strategy_bias": "bearish",
            }
        },
        timeframe_snapshots={
            "4h": {"bias": "neutral"},
            "1d": {"bias": "bearish"},
            "1w": {"bias": "bearish"},
        },
    )

    brief = summary["decision_brief"]
    assert brief["version"] == "monitoring_decision_brief_v1"
    keys = [row["key"] for row in brief["rows"]]
    assert keys[0] == "market_situation"
    assert "key_risk" in keys
    # trading_guidance is gone; risk_invalidation is renamed.
    assert "trading_guidance" not in keys
    assert "risk_invalidation" not in keys
    # The conflict (4h neutral vs 1d/1w bearish) is not unanimous, so the
    # mtf_breakdown row should appear.
    assert "mtf_breakdown" in keys


def test_decision_brief_omits_mtf_breakdown_when_aligned() -> None:
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {"direction": "bullish"},
            "divergence_summary": {"overall": {"tone": "bullish"}},
        },
        strategy_bundle={
            "decision": {
                "strategy_state": "ready",
                "strategy_bias": "bullish",
            }
        },
        timeframe_snapshots={
            "4h": {"bias": "bullish"},
            "1d": {"bias": "bullish"},
            "1w": {"bias": "bullish"},
        },
    )
    keys = [row["key"] for row in summary["decision_brief"]["rows"]]
    assert keys == ["market_situation", "key_risk"]


def test_decision_brief_omits_mtf_breakdown_when_no_data() -> None:
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {"direction": "bearish"},
        },
    )
    keys = [row["key"] for row in summary["decision_brief"]["rows"]]
    assert "mtf_breakdown" not in keys
    assert "market_situation" in keys
    assert "key_risk" in keys


def test_decision_brief_preserves_legacy_fields() -> None:
    summary = TerminalSummaryEngine().build(
        technical_observations=[{"indicator_key": "ema_20", "value_num": 100}],
    )
    legacy_keys = {
        "regime",
        "bias",
        "confidence",
        "headline",
        "module_scores",
        "main_conflict",
        "strategy_implication",
        "watch_points",
        "bullish_reversal_conditions",
        "bearish_continuation_conditions",
        "evidence",
    }
    assert legacy_keys.issubset(summary)
    assert "decision_brief" in summary


def test_decision_brief_marks_degraded_when_alerts_missing() -> None:
    summary = TerminalSummaryEngine().build(
        timeframe_snapshots={"4h": {"bias": "bearish"}, "1d": {"bias": "bearish"}},
    )
    alignment = summary["decision_brief"]["source_alignment"]
    assert alignment["consistency"] == "degraded"
    assert "alerts_bundle" in alignment["missing_sources"]
    assert "strategy_bundle" in alignment["missing_sources"]


def test_decision_brief_detects_cross_source_conflict() -> None:
    """T09: cross-source conflict surfaces in source_alignment and in the
    market_situation summary / mtf_breakdown row.
    """
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {"direction": "bearish", "state": "pressure"},
            "divergence_summary": {"overall": {"tone": "bullish"}},
        },
        strategy_bundle={
            "decision": {
                "strategy_state": "ready",
                "strategy_bias": "bullish",
                "strategy_permission": "允许试探",
            }
        },
        timeframe_snapshots={
            "4h": {"bias": "bullish"},
            "1d": {"bias": "bearish"},
            "1w": {"bias": "bullish"},
        },
    )
    alignment = summary["decision_brief"]["source_alignment"]
    assert alignment["consistency"] == "conflict"
    assert any("方向证据冲突" in item for item in alignment["conflicts"])
    rows_by_key = {row["key"]: row for row in summary["decision_brief"]["rows"]}
    market = rows_by_key["market_situation"]
    assert market["tone"] == "warning"
    assert "方向冲突" in market["summary"]
    # The 4h/1d/1w line in source_alignment.conflicts is still emitted
    # so the matrix / history endpoint can read it.
    assert any("4h/1d/1w" in item for item in alignment["conflicts"])
    # The mtf_breakdown row carries the per-TF list.
    mtf = rows_by_key["mtf_breakdown"]
    joined = " ".join([mtf["summary"], *mtf["bullets"]])
    assert "1w" in joined
    assert "1d" in joined
    assert "4h" in joined


def test_decision_brief_no_longer_renders_strategy_gates() -> None:
    """T09: the overview is a summary layer; the strategy page owns the
    gates, the no_trade_reasons, the next_trigger and the plan levels.
    None of those should appear in the overview rows.
    """
    summary = TerminalSummaryEngine().build(
        alerts_bundle={"chip_structure": {"direction": "bearish"}},
        strategy_bundle={
            "decision": {
                "strategy_state": "blocked",
                "strategy_permission": "禁止追单",
                "strategy_bias": "bearish",
                "gates": ["OI 不足", "流动性不足"],
                "no_trade_reasons": ["合约准入未通过"],
                "next_trigger": "等待 4H 突破",
            }
        },
        timeframe_snapshots={"4h": {"bias": "bearish"}, "1d": {"bias": "bearish"}},
    )
    joined_all = " ".join(
        row["summary"] + " " + " ".join(row["bullets"]) for row in summary["decision_brief"]["rows"]
    )
    # The strategy page owns these — they must NOT leak into the overview.
    assert "OI 不足" not in joined_all
    assert "合约准入" not in joined_all
    assert "等待 4H 突破" not in joined_all
    assert "禁止追单" not in joined_all
    # The market_situation row no longer cites the retired chip source.
    market = next(
        row for row in summary["decision_brief"]["rows"] if row["key"] == "market_situation"
    )
    assert "alerts.chip_structure" not in market["source_refs"]


def test_decision_brief_does_not_use_unconditional_trade_language() -> None:
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {"direction": "bullish"},
            "divergence_summary": {"overall": {"tone": "bullish"}},
        },
        strategy_bundle={
            "decision": {
                "strategy_state": "ready",
                "strategy_bias": "bullish",
                "strategy_permission": "允许条件触发",
                "next_trigger": {"timeframe": "4h", "condition": "站稳 VWAP50"},
            }
        },
        timeframe_snapshots={
            "4h": {"bias": "bullish"},
            "1d": {"bias": "bullish"},
            "1w": {"bias": "bullish"},
        },
    )
    joined = " ".join(
        row["summary"] + " ".join(row["bullets"]) for row in summary["decision_brief"]["rows"]
    )
    forbidden = ["现在开多", "现在开空", "立刻追多", "立刻追空", "无脑开多", "无脑开空"]
    for token in forbidden:
        assert token not in joined
    assert "确认" in joined or "等待" in joined or "允许" in joined


# ---------------------------------------------------------------------------
# Multi-period conflict matrix tests (V1.5 P3)
# ---------------------------------------------------------------------------


def test_decision_brief_matrix_has_six_rows_in_fixed_order() -> None:
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {"direction": "bearish", "confidence_score": 0.7},
        },
        strategy_bundle={
            "decision": {
                "strategy_bias": "bearish",
                "strategy_state": "blocked",
                "confidence_score": 0.6,
            }
        },
        timeframe_snapshots={
            "4h": {"bias": "bearish", "confidence": 0.5},
            "1d": {"bias": "bearish", "confidence": 0.8},
            "1w": {"bias": "bearish", "confidence": 0.7},
        },
    )
    matrix = summary["decision_brief"]["source_alignment"]["matrix"]
    assert [row["key"] for row in matrix] == [
        "1w_trend",
        "1d_bias",
        "4h_trigger",
        "chip_structure",
        "divergence_summary",
        "strategy_gates",
    ]
    weights = [row["weight"] for row in matrix]
    assert 0.99 <= sum(weights) <= 1.01
    for row in matrix:
        assert row["direction"] in {"bullish", "bearish", "neutral", "missing"}
        assert 0.0 <= row["evidence_strength"] <= 1.0


def test_decision_brief_matrix_marks_missing_sources() -> None:
    summary = TerminalSummaryEngine().build(
        timeframe_snapshots={"1d": {"bias": "bearish", "confidence": 0.8}},
    )
    matrix = summary["decision_brief"]["source_alignment"]["matrix"]
    by_key = {row["key"]: row for row in matrix}
    assert by_key["1d_bias"]["direction"] == "bearish"
    assert by_key["1w_trend"]["direction"] == "missing"
    assert by_key["4h_trigger"]["direction"] == "missing"
    assert by_key["chip_structure"]["direction"] == "missing"
    assert by_key["divergence_summary"]["direction"] == "missing"
    assert by_key["strategy_gates"]["direction"] == "missing"
    assert by_key["1w_trend"]["evidence_strength"] == 0.0


def test_decision_brief_matrix_reflects_cross_source_conflict() -> None:
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {"direction": "bullish", "confidence_score": 0.7},
        },
        strategy_bundle={
            "decision": {
                "strategy_bias": "bullish",
                "strategy_state": "ready",
                "confidence_score": 0.8,
            }
        },
        timeframe_snapshots={
            "4h": {"bias": "bullish", "confidence": 0.6},
            "1d": {"bias": "bearish", "confidence": 0.7},
            "1w": {"bias": "bearish", "confidence": 0.8},
        },
    )
    matrix = summary["decision_brief"]["source_alignment"]["matrix"]
    by_key = {row["key"]: row for row in matrix}
    # 4h bullish vs 1d/1w bearish should be a multi-period conflict.
    assert by_key["4h_trigger"]["direction"] == "bullish"
    assert by_key["1d_bias"]["direction"] == "bearish"
    assert by_key["1w_trend"]["direction"] == "bearish"
    assert summary["decision_brief"]["source_alignment"]["consistency"] == "conflict"


# ---------------------------------------------------------------------------
# evidence_strength and tone demotion (V1.5 P3)
# ---------------------------------------------------------------------------


def test_decision_brief_rows_carry_evidence_strength() -> None:
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {"direction": "bearish", "confidence_score": 0.8},
        },
        strategy_bundle={
            "decision": {
                "strategy_bias": "bearish",
                "strategy_state": "blocked",
                "confidence_score": 0.7,
            }
        },
        timeframe_snapshots={
            "4h": {"bias": "bearish", "confidence": 0.6},
            "1d": {"bias": "bearish", "confidence": 0.8},
            "1w": {"bias": "bearish", "confidence": 0.7},
        },
    )
    for row in summary["decision_brief"]["rows"]:
        assert "evidence_strength" in row
        assert 0.0 <= row["evidence_strength"] <= 1.0
    risk = next(r for r in summary["decision_brief"]["rows"] if r["key"] == "key_risk")
    assert risk["tone"] == "warning"
    assert risk["evidence_strength"] == 0.0


def test_decision_brief_demotes_tone_when_evidence_strength_low() -> None:
    summary = TerminalSummaryEngine().build()
    for row in summary["decision_brief"]["rows"]:
        # Without any optional inputs every source is missing so the row's
        # evidence_strength collapses to 0.0 and the tone must demote to
        # warning. Key risk row is always warning.
        assert row["evidence_strength"] == 0.0
        assert row["tone"] == "warning"
        if row["key"] != "key_risk":
            # Strength = 0 means no independent evidence: the message must
            # therefore say "no conclusion can be drawn", not "limited
            # confidence", which would still imply a verdict exists.
            assert "证据强度 0%" in row["summary"]
            assert "无法得出方向结论" in row["summary"]
            assert "置信度有限" not in row["summary"]


def test_decision_brief_partial_evidence_uses_limited_confidence_message() -> None:
    """Strength between 0 and the 0.5 threshold still admits a verdict,
    just at low confidence — distinct wording from the 0% case."""
    from app.services.terminal_summary_engine import _apply_evidence_strength

    row = _apply_evidence_strength({"summary": "原始判断"}, 0.3)
    assert row["tone"] == "warning"
    assert "证据强度 30%" in row["summary"]
    assert "置信度有限" in row["summary"]
    assert "无法得出方向结论" not in row["summary"]

    zero_row = _apply_evidence_strength({"summary": "原始判断"}, 0.0)
    assert "证据强度 0%" in zero_row["summary"]
    assert "无法得出方向结论" in zero_row["summary"]


def test_decision_brief_partial_evidence_keeps_directional_tone() -> None:
    summary = TerminalSummaryEngine().build(
        alerts_bundle={
            "chip_structure": {
                "direction": "bullish",
                "confidence_score": 0.9,
                "evidence_quality": "high",
            },
        },
        strategy_bundle={
            "decision": {
                "strategy_bias": "bullish",
                "strategy_state": "ready",
                "strategy_permission": "允许条件触发",
                "confidence_score": 0.9,
            }
        },
        timeframe_snapshots={
            "4h": {"bias": "bullish", "confidence": 0.7},
            "1d": {"bias": "bullish", "confidence": 0.8},
            "1w": {"bias": "bullish", "confidence": 0.8},
        },
    )
    for row in summary["decision_brief"]["rows"]:
        # All real sources are well above 0.5 so the row's evidence_strength
        # must not be 0 and the demotion prefix must not be applied to the
        # summary (the key_risk row is always warning regardless).
        if row["key"] != "key_risk":
            assert row["evidence_strength"] >= 0.5, row
            assert "证据强度" not in row["summary"], row
        else:
            assert row["tone"] == "warning"


def test_display_only_indicators_do_not_lower_macro_confidence() -> None:
    """Unscored is not the same as missing.

    Regression (2026-09-22): the macro overview carries 48 indicators of which
    11 are display-only (Fed balance sheet, M2, SPY…) — real data, no scoring
    rule. Charging them against confidence as missing data pulled the module
    confidence down while every indicator was live, and it is what produced
    "数据置信度 不足" next to a ready snapshot on the monitoring page.
    """
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 61,
            "score_band": "温和偏暖",
            # 37/37 scorable scored, 11 display-only of 48 total.
            "data_completeness": {
                "effective_count": 37,
                "scorable_count": 37,
                "total_count": 48,
            },
            "layers": [],
        },
    )

    macro = summary["module_scores"]["macro"]
    assert macro["confidence"] == 0.75, (
        "a full scorable set must not be penalised for display-only members"
    )
    assert macro["impact"] == "neutral" or macro["impact"] in {
        "mild_bullish",
        "risk_support",
        "neutral",
    }


def test_genuine_macro_gaps_still_lower_confidence_with_scorable_count() -> None:
    """Guard the guard: with scorable_count present, real gaps must still bite."""
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 50,
            "score_band": "宏观中性",
            "data_completeness": {
                "effective_count": 2,
                "scorable_count": 10,
                "total_count": 20,
            },
            "layers": [],
        },
    )

    macro = summary["module_scores"]["macro"]
    assert macro["confidence"] <= 0.42


def test_macro_confidence_falls_back_for_payloads_without_scorable_count() -> None:
    """Cached macro payloads written before scorable_count existed must keep the
    previous semantics rather than silently reading as perfect coverage."""
    summary = TerminalSummaryEngine().build(
        macro_overview={
            "total_score": 50,
            "score_band": "宏观中性",
            "data_completeness": {"effective_count": 1, "total_count": 10},
        },
    )

    assert summary["module_scores"]["macro"]["confidence"] <= 0.42
