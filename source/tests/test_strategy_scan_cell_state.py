"""Guards for the opportunity-matrix cell vocabulary (2026-09-22, stale-serving 2026-09-23).

What went wrong, and what these tests pin:

1. The matrix called a payload with no usable data "等待确认" whenever the cell
   was not promoted. A 13-day-old cached cell therefore read as a market
   conclusion ("nothing to confirm") instead of "this cell has no data".
2. A cell whose payload *did* carry a direction was painted as "—" as soon as
   the strict gate rejected it, while the detail drawer for the same
   instrument × timeframe showed 做空 / 看空. Two surfaces, two stories.
3. The same "no result" situation appeared under two different words
   ("数据构建中" for missing cells, "等待确认" for the rest).
4. A stale published direction must remain visible as history while its
   cell is disabled and neutral. It is not a current trading opportunity.
5. Rejected, missing and stale cells never receive opportunity styling or
   enter the ranked trade list. Only a fresh qualified cell is promoted.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ROOT_MATRIX = "app/static/pages/strategy/renderScanMatrix.js"


def _matrix_source() -> str:
    return (ROOT / ROOT_MATRIX).read_text(encoding="utf-8")


def _cell_state_module() -> str:
    """The helper slice of renderScanMatrix.js, runnable by node.

    Include the same shared execution-level validator used by the browser.
    """
    source = _matrix_source()
    start = source.index("const DATA_PENDING_STATES")
    end = source.index("const DIRECTION_ICON_PATH")
    levels = (ROOT / "app/static/pages/strategy/executionLevels.js").read_text(encoding="utf-8")
    levels = levels.replace(
        "export function hasValidExecutionLevels", "function hasValidExecutionLevels"
    )
    return levels + source[start:end].replace("export function cellState", "function cellState")


def _cell_state(item) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = (
        _cell_state_module() + f"\nconsole.log(JSON.stringify(cellState({json.dumps(item)})));\n"
    )
    result = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"node failed: {result.stderr}"
    return json.loads(result.stdout.strip())


def _fresh(**overrides) -> dict:
    base = {
        "instrument_id": "eth-usdt-perp",
        "instrument_code": "ETH",
        "timeframe": "1d",
        "direction": "SHORT",
        "direction_label": "做空",
        "cache_state": "fresh",
        "qualified": False,
        "qualification_reasons": ["risk_reward_below_gate"],
        "entry_zone": [80000, 81000],
        "stop_loss": 85000,
        "take_profit_1": 75000,
        "horizon_target": 70000,
    }
    base.update(overrides)
    return base


def test_stale_directional_cell_is_not_a_current_opportunity():
    """Show the previous direction as history, with no current permission."""
    state = _cell_state(_fresh(cache_state="stale", direction="LONG", direction_label="做多"))

    assert state["kind"] == "stale"
    assert state["label"] == "数据更新中"
    assert state["direction"] == "上次：做多"
    assert state["directionKey"] == ""
    assert state["tone"] == "neutral"
    assert state["clickable"] is False
    assert "更新" in state["tooltip"]
    assert "不代表当前交易许可" in state["tooltip"]


def test_stale_short_is_historical_without_directional_promotion():
    state = _cell_state(_fresh(cache_state="stale", direction="SHORT", direction_label="做空"))
    assert state["direction"] == "上次：做空"
    assert state["tone"] == "neutral"
    assert state["clickable"] is False


def test_stale_directionless_cell_stays_pending():
    """A stale cell with no direction has nothing to serve — pending."""
    state = _cell_state(_fresh(cache_state="stale", direction="WAIT", direction_label="等待"))

    assert state["kind"] == "stale"
    assert state["label"] == "数据更新中"
    assert state["direction"] == ""


def test_missing_warming_error_share_the_same_visible_label():
    labels = {
        state
        for state in (
            _cell_state(_fresh(cache_state="missing"))["label"],
            _cell_state(_fresh(cache_state="warming"))["label"],
            _cell_state(_fresh(cache_state="error"))["label"],
        )
    }
    assert labels == {"数据准备中"}, f"data states must share one word, got {labels}"


def test_unpublished_cells_stay_closed():
    assert _cell_state(_fresh(cache_state="missing"))["clickable"] is False
    assert _cell_state(_fresh(cache_state="warming"))["clickable"] is False
    assert _cell_state(_fresh(cache_state="error"))["clickable"] is False
    assert _cell_state(_fresh(cache_state="stale"))["clickable"] is False
    assert (
        _cell_state(_fresh(cache_state="stale", direction="WAIT", direction_label="等待"))[
            "clickable"
        ]
        is False
    )


def test_rejected_directional_cell_is_not_listed_as_an_opportunity():
    state = _cell_state(_fresh())

    assert state["kind"] == "idle"
    assert state["direction"] == ""
    assert state["primary"] == "无机会"
    assert state["label"] == ""  # 结论在主文本，不再重复副标签
    assert state["tone"] == "neutral"
    assert state["clickable"] is True
    assert "盈亏比不足" in state["tooltip"]


def test_promoted_cell_paints_only_the_direction():
    state = _cell_state(_fresh(qualified=True, qualification_reasons=[]))

    assert state["kind"] == "qualified"
    assert state["direction"] == "做空"
    assert state["tone"] == "bearish"
    assert state["label"] == ""


def test_qualified_cell_with_missing_price_never_becomes_an_opportunity():
    state = _cell_state(_fresh(qualified=True, entry_zone=[None, 81000]))
    assert state["kind"] == "plan"
    assert state["label"] == "计划待核验"
    assert state["clickable"] is False


def test_directionless_fresh_cell_is_the_only_wait_state():
    state = _cell_state(
        _fresh(direction="WAIT", direction_label="等待", qualification_reasons=["no_direction"])
    )

    assert state["kind"] == "idle"
    assert state["direction"] == ""
    assert state["primary"] == "无机会"
    assert state["label"] == ""  # 结论在主文本，不再重复副标签
    assert "多周期无方向" in state["tooltip"]


def test_matrix_drops_raw_gate_codes_from_the_visible_cell():
    source = _matrix_source()
    # Reasons surface as Chinese labels through the tooltip, never as raw codes.
    assert "GATE_REASON_LABELS" in source
    assert "本周期未形成完整交易计划：" in source


def _scan_item(**overrides):
    from app.services.strategy_unified.opportunity_scanner import (
        _extract_scan_item,
    )

    payload = {
        "status": "ready",
        "degraded_components": [],
        "timeframe_stack": [
            {
                # NOTE: the cell under test is 1d (not 1w) on purpose — the
                # removed fallback only fired for the trade_timeframe and
                # direction_timeframes (["1d", "4h"]), so a 1w cell never
                # borrowed anything and cannot guard the regression.
                "timeframe": "1d",
                "direction": "SHORT",
                "confidence": 94.1,
                # Invalid SHORT geometry: support/resistance ABOVE current —
                # no valid risk or reward can be built from this cell.
                "current_price": 86519.8,
                "key_support": 89548.78,
                "key_resistance": 89907.69,
                "invalidation": 99932.44,
                "long_score": 42.0,
                "short_score": 60.4,
                "freshness": "fresh",
                "verdict_label": "CONTEXT_ALIGNED_SHORT",
                "evidence": ["偏空观察"],
            }
        ],
        "signal_coverage": [],
        "evidence_trace": [],
        "trade_decision": {
            "side": "SHORT",
            "trade_timeframe": "4h",
            "direction_timeframes": ["1d", "4h"],
            "position_cap": "standard",
            "risk_reward": {"value": 2.17},
        },
        "direction_resolution": {},
    }
    return _extract_scan_item(payload, "btc-usdt-perp", "BTC", "1d", **overrides)


def test_timeframe_cell_never_borrows_decision_level_rr():
    """The 1d cell must not display the 4h trade plan's 2.17: its own
    geometry is invalid (support above price for a SHORT), so RR is 0
    and the gate rejects it — instead of showing a passing number that
    the drawer cannot reproduce for this timeframe."""
    item = _scan_item()
    assert item.risk_reward == 0.0
    assert "risk_reward_below_gate" in item.qualification_reasons
    assert item.qualified is False


def test_ranked_summary_skips_plan_validation_line():
    """The ranked summary must not say "策略价位无效": node evidence[0]
    is the bundle validator's verdict on the raw per-timeframe plan, not
    the unified trade plan the drawer shows. Skip it, use the next line."""
    from app.services.strategy_unified.opportunity_scanner import (
        _extract_scan_item,
    )

    payload = {
        "status": "ready",
        "degraded_components": [],
        "timeframe_stack": [
            {
                "timeframe": "1d",
                "direction": "SHORT",
                "confidence": 100.0,
                "current_price": 125.0,
                "key_support": 116.55,
                "key_resistance": 126.04,
                "invalidation": 129.61,
                "long_score": 37.0,
                "short_score": 62.0,
                "freshness": "fresh",
                "verdict_label": "CONTEXT_ALIGNED_SHORT",
                "evidence": [
                    "当前策略状态为“策略价位无效”，策略倾向为“偏空”。",
                    "多头分 37.14，空头分 62.25，中性分 41.43。",
                ],
            }
        ],
        "signal_coverage": [],
        "evidence_trace": [],
        "trade_decision": {
            "side": "SHORT",
            "trade_timeframe": "4h",
            "direction_timeframes": ["1d", "4h"],
            "position_cap": "standard",
            "risk_reward": {"value": 2.2},
            "primary_reason": {"message": "1H 尚未与日线方向一致，等待触发。"},
        },
        "direction_resolution": {},
    }
    item = _extract_scan_item(payload, "okb-usdt-perp", "OKB", "1d")
    assert "策略价位无效" not in item.summary
    assert item.summary.startswith("CONTEXT_ALIGNED_SHORT")
    assert "多头分" in item.summary


def test_cell_execution_levels_belong_to_selected_execution_period():
    """Only a qualified 4H cell can expose the matching 4H plan levels."""
    from app.services.strategy_unified.opportunity_scanner import (
        _cell_execution_levels,
    )

    payload = {
        "status": "ready",
        "degraded_components": [],
        "timeframe_stack": [
            {
                "timeframe": "4h",
                "direction": "SHORT",
                "confidence": 100.0,
                "current_price": 97.4,
                "key_support": 90.3,
                "key_resistance": 97.7,
                "invalidation": 100.5,
                "long_score": 33.0,
                "short_score": 60.0,
                "freshness": "fresh",
                "verdict_label": "CONTEXT_ALIGNED_SHORT",
                "evidence": ["偏空观察"],
            }
        ],
        "signal_coverage": [],
        "evidence_trace": [],
        "horizon_views": {"tactical": {"direction": "SHORT"}},
        "trade_decision": {
            "side": "SHORT",
            "trade_timeframe": "4h",
            "direction_timeframes": ["1d", "4h"],
            "position_cap": "standard",
            "permission": "allow",
            "risk_reward": {"value": 2.2},
            "primary_reason": {"message": "等待触发"},
        },
        "direction_resolution": {},
        "trade_plans": [
            {
                "plan_type": "STRATEGIC_RISK_REDUCTION",
                "direction": "SHORT",
                "entry_zone": [98.12],
                "stop_loss": 98.12,
                "take_profit": [],
            },
            {
                "plan_type": "TACTICAL_SHORT",
                "direction": "SHORT",
                "entry_zone": [97.34, 97.73],
                "stop_loss": 100.54,
                "take_profit": [
                    {"label": "TP1", "price": 90.3},
                    {"label": "TP2", "price": 76.64},
                ],
            },
        ],
    }
    assert _cell_execution_levels(payload, "SHORT", "4h") == ([97.34, 97.73], 100.54, 90.3)
    assert _cell_execution_levels(payload, "SHORT", "1d") == ([], None, None)
    assert _cell_execution_levels(payload, "WAIT", "4h") == ([], None, None)
    assert _cell_execution_levels({"trade_plans": []}, "SHORT", "4h") == ([], None, None)
    from app.services.strategy_unified.opportunity_scanner import _extract_scan_item_legacy

    item = _extract_scan_item_legacy(payload, "hype-usdt-perp", "HYPE", "4h")
    assert item.qualified
    assert item.entry_zone == [97.34, 97.73]
    assert item.stop_loss == 100.54
    assert item.take_profit_1 == 90.3


# ---------------------------------------------------------------------------
# 2026-11-11（用户可用性优化 批次3）：语义不得塌缩成同一视觉
#
# 缺陷背景：pending（还没算）与 idle（算完了确实没机会）的 direction 都是
# 空串，渲染层此前对二者都输出同一个大号横杠，只剩 1px 边框与一行小字不同。
# 两者对应完全相反的用户行动（「等」vs「今天没有」），不能共用同一画面。
# ---------------------------------------------------------------------------


def test_pending_and_idle_say_different_things():
    pending = _cell_state(_fresh(cache_state="warming"))
    idle = _cell_state(_fresh())

    assert pending["kind"] == "pending"
    assert idle["kind"] == "idle"
    # pending 不画主文本（未定论），idle 的主文本就是结论。
    assert pending["primary"] == ""
    assert idle["primary"] == "无机会"


def test_idle_does_not_repeat_its_conclusion_in_the_sub_label():
    """主文本与副文本不得同义重复。

    缺陷背景（2026-11-11 视觉复核）：曾同时输出主文本「无」与副标签「无机会」，
    两行说的是同一件事；pytest 分别断言两个字段都过，但没人看叠在一起的样子。
    """
    idle = _cell_state(_fresh())
    assert idle["primary"] == "无机会"
    assert idle["label"] == "", f"idle 不应再有副标签，当前为 {idle['label']!r}"


def test_idle_primary_is_a_conclusion_not_a_missing_value_marker():
    """「无机会」是结论；「—」在中文界面读作缺数据，不能用于已定论的无机会。"""
    idle = _cell_state(_fresh())
    assert idle["primary"] not in ("", "—")


def test_dash_is_reserved_for_missing_execution_levels():
    """唯一保留横杠的场景：有方向但价位缺项。"""
    plan = _cell_state(_fresh(qualified=True, entry_zone=[None, 81000]))
    assert plan["kind"] == "plan"
    assert plan["label"] == "计划待核验"
    assert plan["primary"] == "—"


def test_stale_without_direction_does_not_paint_a_dash():
    """过期且无方向时不能画横杠，否则与 idle 混淆。"""
    state = _cell_state(_fresh(cache_state="stale", direction="", direction_label=""))
    assert state["kind"] == "stale"
    assert state["direction"] == ""
    assert state["primary"] == ""


def test_qualified_uses_direction_as_primary_text():
    state = _cell_state(_fresh(qualified=True, qualification_reasons=[]))
    assert state["kind"] == "qualified"
    assert state["primary"] == "做空"
    assert state["label"] == ""


def test_every_cell_kind_declares_primary_text():
    """五种 kind 都必须显式声明 primary，避免新状态漏画或误用兜底横杠。"""
    states = {
        "pending": _cell_state(_fresh(cache_state="warming")),
        "stale": _cell_state(_fresh(cache_state="stale")),
        "plan": _cell_state(_fresh(qualified=True, entry_zone=[None, 81000])),
        "idle": _cell_state(_fresh()),
        "qualified": _cell_state(_fresh(qualified=True, qualification_reasons=[])),
    }
    for kind, state in states.items():
        assert "primary" in state, f"{kind} 未声明 primary"
    # pending / idle 必须真正不同（视觉分离的核心断言）
    assert states["pending"]["primary"] != states["idle"]["primary"]


def test_rendered_cell_does_not_emit_duplicate_conclusion_lines():
    """渲染出的单元格 DOM 里不能出现两行同义结论。

    这一条是本轮新增的「看渲染结果」断言：之前的测试只检查 cellState 的字段，
    两个字段各自正确但叠加后重复，字段级断言无法发现。
    """
    if shutil.which("node") is None:
        pytest.skip("node not available")
    source = _matrix_source()
    levels = (ROOT / "app/static/pages/strategy/executionLevels.js").read_text(encoding="utf-8")
    levels = levels.replace(
        "export function hasValidExecutionLevels", "function hasValidExecutionLevels"
    )
    start = source.index("const DATA_PENDING_STATES")
    end = source.index("export function bindScanMatrix")
    body = source[start:end]
    body = body.replace("export function cellState", "function cellState")
    body = body.replace("function renderCell", "function renderCell")
    # 去掉 ES module export 关键字后整体求值，直接拿到 renderCell 的 HTML 输出
    body = body.replace("export const", "const").replace("export function", "function")
    # renderCell 依赖 core/dom.js 的 escapeHtml；切片里没有 import，这里补一个
    # 与生产实现同义的桩（只做最小 HTML 转义），避免为了测试去加载整条模块图。
    shim = r"""
function escapeHtml(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
"""
    script = (
        shim
        + levels
        + body
        + "\nconst html = renderCell("
        + json.dumps(_fresh())
        + ", 'eth-usdt-perp', '1d');"
        + "\nconst strong = (html.match(/<strong[^>]*>([^<]*)<\\/strong>/) || [])[1] || '';"
        + "\nconst small = (html.match(/<small>([^<]*)<\\/small>/) || [])[1] || '';"
        + "\nconsole.log(JSON.stringify({strong: strong.trim(), small: small.trim()}));"
    )
    result = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"node failed: {result.stderr}"
    out = json.loads(result.stdout.strip())
    # idle：主文本给出结论，不再有副标签
    assert out["strong"] == "无机会", out
    assert out["small"] == "", f"副标签不应与主文本同义重复，当前 {out['small']!r}"


# ---------------------------------------------------------------------------
# 2026-11-16（FIX-1/A3+A5，交易有效性审查 P2）：plan 态必须独立且可达
#
# 缺陷背景：真实 WAIT_LEVELS 单元（有方向缺价位）被 opportunity_scanner
# 清空方向后按 idle 渲染「无机会」，与同屏结论行「另有 N 格已有方向但
# 进出场价位待补齐」自相矛盾；scan_safety 撤下的畸形计划被按 pending
# 「数据准备中」渲染；plan 与 pending 共用 scan-cell-pending 虚线扫光
# 样式，两种语义视觉不可分。
# ---------------------------------------------------------------------------


def _matrix_module() -> str:
    """renderScanMatrix.js 的 helper 切片 + executionLevels.js，node 可整体求值。"""
    source = _matrix_source()
    start = source.index("const DATA_PENDING_STATES")
    end = source.index("export function bindScanMatrix")
    body = source[start:end].replace("export const", "const").replace("export function", "function")
    levels = (ROOT / "app/static/pages/strategy/executionLevels.js").read_text(encoding="utf-8")
    levels = levels.replace(
        "export function hasValidExecutionLevels", "function hasValidExecutionLevels"
    )
    shim = r"""
function escapeHtml(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
"""
    return shim + levels + body


def _node_json(expr: str) -> object:
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = _matrix_module() + f"\nconsole.log(JSON.stringify({expr}));\n"
    result = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"node failed: {result.stderr}"
    return json.loads(result.stdout.strip())


def test_wait_levels_cell_renders_plan_not_idle():
    """真实 WAIT_LEVELS 单元（opportunity_scanner 归一方向后只剩门禁码）
    必须落 plan 态，不得按 idle「无机会」渲染——否则与结论行「另有 N 格
    已有方向但进出场价位待补齐」自相矛盾。"""
    state = _cell_state(
        _fresh(
            direction="WAIT",
            direction_label="无机会",
            qualified=False,
            qualification_reasons=["WAIT_LEVELS"],
            entry_zone=[],
            stop_loss=None,
            take_profit_1=None,
            horizon_target=None,
        )
    )
    assert state["kind"] == "plan"
    assert state["primary"] == "—"
    assert state["label"] == "计划待核验"
    assert state["clickable"] is False
    assert state["primary"] != "无机会"


def test_scan_safety_withdrawn_cell_renders_plan_not_data_pending():
    """scan_safety 撤下的畸形计划（cache_state=missing + invalid_execution_levels）
    是「计划待核验」而不是「数据准备中」——它被撤的原因是价位核验失败。"""
    state = _cell_state(
        _fresh(
            cache_state="missing",
            direction="WAIT",
            direction_label="计划待核验",
            qualified=False,
            qualification_reasons=["invalid_execution_levels"],
            entry_zone=[],
            stop_loss=None,
            take_profit_1=None,
            horizon_target=None,
        )
    )
    assert state["kind"] == "plan"
    assert state["primary"] == "—"
    assert state["label"] == "计划待核验"
    assert state["clickable"] is False


def test_plan_gap_reason_on_error_cache_stays_data_pending():
    """数据管线故障（error/warming）优先于 plan 判定：先把数据读出来再说。"""
    for cache_state in ("warming", "error"):
        state = _cell_state(_fresh(cache_state=cache_state, qualification_reasons=["WAIT_LEVELS"]))
        assert state["kind"] == "pending", cache_state
        assert state["label"] == "数据准备中", cache_state


def test_plan_state_uses_its_own_class_not_pending_sweep():
    """A5：plan 不得与 pending 共用 scan-cell-pending（虚线 + 扫光）视觉。"""
    out = _node_json(
        "renderCell("
        + json.dumps(
            _fresh(
                direction="WAIT",
                direction_label="无机会",
                qualified=False,
                qualification_reasons=["WAIT_LEVELS"],
                entry_zone=[],
                stop_loss=None,
                take_profit_1=None,
                horizon_target=None,
            )
        )
        + ", 'eth-usdt-perp', '1d')"
    )
    assert "scan-cell-plan" in out, out
    assert "scan-cell-pending" not in out, out
    assert 'data-kind="plan"' in out, out

    source = _matrix_source()
    assert 'cls.push("scan-cell-plan")' in source
    # plan 样式随矩阵局部下发：实线弱底、无扫光，与 pending 严格区分。
    style_start = source.index(".scan-cell-plan .scan-cell-btn")
    style_block = source[style_start : source.index("}", style_start)]
    assert "1px solid" in style_block, style_block
    assert "dashed" not in style_block, "plan 不能用虚线（虚线 = 未定论/pending）"
    assert "animation" not in style_block, "plan 不能带扫光（扫光 = 数据准备中）"


def test_plan_cells_count_as_computed_and_feed_wait_levels_summary():
    """结论行「另有 N 格已有方向但进出场价位待补齐」必须与格子一致：
    plan 格是「已计算完成」（computed），WAIT_LEVELS 计数来自真实门禁码。"""
    plan_item = _fresh(
        direction="WAIT",
        direction_label="无机会",
        qualified=False,
        qualification_reasons=["WAIT_LEVELS"],
        entry_zone=[],
        stop_loss=None,
        take_profit_1=None,
        horizon_target=None,
    )
    idle_item = _fresh(qualification_reasons=["no_direction"])
    pending_item = _fresh(cache_state="warming", qualification_reasons=[])
    summary = _node_json(
        "summarizeMatrixCells("
        + json.dumps([plan_item, plan_item, plan_item, idle_item, idle_item, pending_item])
        + ")"
    )
    assert summary["total"] == 6
    assert summary["computed"] == 5  # 3 plan + 2 idle 都是算完的
    assert summary["pending"] == 1
    assert summary["waitLevels"] == 3
