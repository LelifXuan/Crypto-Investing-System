"""Regression guards for the CIS UI3 remediation round (2026-10-02).

Each section pins one UI3 finding's minimal fix. Static assertions follow the
established guard-test pattern (see test_ui_audit_p2_unreleased_fixes.py).

Sections:
- UI3-STATE-003: strategy ranked empty panel is structured, not dead white
- UI3-COPY-001: strategy waiting states carry progress semantics
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STRATEGY_INDEX = (ROOT / "app/static/pages/strategy/index.js").read_text(encoding="utf-8")
RENDER_RANKED = (ROOT / "app/static/pages/strategy/renderScanRanked.js").read_text(encoding="utf-8")
RENDER_MATRIX = (ROOT / "app/static/pages/strategy/renderScanMatrix.js").read_text(encoding="utf-8")
STYLES = (ROOT / "app/static/styles.css").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# UI3-STATE-003: strategy ranked 空态结构化
# ---------------------------------------------------------------------------

def test_state003_ranked_empty_panel_is_structured() -> None:
    """ranked 空态必须包含标题 + 运行状态 + 下一步动作三段语义内容。"""
    assert "rankedEmptyState" in RENDER_RANKED, (
        "renderScanRanked.js must build a structured empty panel "
        "(title + scan-alive status + next action)."
    )
    assert 'class="scan-ranked-empty"' in RENDER_RANKED
    assert "scan-ranked-empty-title" in RENDER_RANKED
    # 诚实语义: 无机会 ≠ 页面故障 —— 空态必须解释门禁与下一步
    assert "当前没有通过完整交易门禁的机会" in RENDER_RANKED
    assert "扫描服务已发布当前快照" in RENDER_RANKED
    assert "查看该周期的方向评分与未通过门槛" in RENDER_RANKED
    # 禁止伪造机会/假数据: 空态渲染路径不得包含任何 rank 卡片 HTML
    empty_body = RENDER_RANKED.split("function rankedEmptyState")[1].split("\n}")[0]
    assert "scan-ranked-card" not in empty_body


def test_state003_cell_summary_helper_exists_and_is_wired() -> None:
    """summarizeMatrixCells 必须存在、输出诚实计数，并被 ranked 空态消费。"""
    assert "export function summarizeMatrixCells" in RENDER_MATRIX
    # 计数只来自真实字段
    assert "cache_state" in RENDER_MATRIX
    assert "qualification_reasons" in RENDER_MATRIX
    # index.js 必须把汇总传给 renderScanRanked
    assert "summarizeMatrixCells(visibleMatrix)" in STRATEGY_INDEX
    assert "cellSummary" in STRATEGY_INDEX


def test_state003_empty_panel_css_defined() -> None:
    """空态容器必须有样式定义（虚线卡，符合空态惯用语言）。"""
    assert ".scan-ranked-empty {" in STYLES
    assert ".scan-ranked-empty-title" in STYLES
    # dashed 边框 = 现有空态惯用语言
    assert "dashed" in STYLES.split(".scan-ranked-empty {")[1].split("}")[0]


# ---------------------------------------------------------------------------
# UI3-COPY-001: 策略等待态进度语义
# ---------------------------------------------------------------------------

def test_copy001_scan_status_line_renders_real_facts() -> None:
    """矩阵上方必须有持续可见的扫描状态行，且只陈述真实事实。"""
    assert "function scanStatusLine" in STRATEGY_INDEX
    # 状态行内容: 快照代际 + 各态单元计数 + 自动更新语义
    assert "快照生成于" in STRATEGY_INDEX
    assert "个单元数据准备中" in STRATEGY_INDEX
    assert "个单元快照更新中" in STRATEGY_INDEX
    assert "后台更新完成后自动替换" in STRATEGY_INDEX
    assert "后台按节奏自动更新" in STRATEGY_INDEX
    # 状态行必须真正上屏（renderScanResults 内拼接在矩阵之前）
    assert "scanStatusLine(data, cellSummary) + staleNotice" in STRATEGY_INDEX


def test_copy001_no_fake_progress() -> None:
    """禁止虚假百分比 / 假进度条 —— 等待语义只允许事实性文案。"""
    for banned in ("progress-bar", "loading-progress"):
        assert banned not in STRATEGY_INDEX, (
            f"strategy index must not fabricate progress ({banned})"
        )
    status_body = STRATEGY_INDEX.split("function scanStatusLine")[1].split("\n}")[0]
    assert "%" not in status_body, (
        "scanStatusLine must not render percentages — the backend exposes no "
        "per-cell progress, so any percent would be fabricated"
    )


def test_copy001_warming_copy_states_bounded_wait() -> None:
    """warming 态文案必须说明系统在做什么且等待有界。"""
    assert "正在准备数据：等待后台发布扫描快照，完成后自动更新。" in STRATEGY_INDEX


def test_copy001_status_line_css_defined() -> None:
    assert ".scan-status-line {" in STYLES
