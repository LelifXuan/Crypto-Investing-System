"""Regression guards for the CIS UI3 remediation round (2026-10-02).

Each section pins one UI3 finding's minimal fix. Static assertions follow the
established guard-test pattern (see test_ui_audit_p2_unreleased_fixes.py).

Sections:
- UI3-STATE-003: strategy ranked empty panel is structured, not dead white
- UI3-COPY-001: strategy waiting states carry progress semantics
- UI3-HIER-001: monitoring summary hierarchy (conclusion vs placeholder)
- UI3-DEN-001: monitoring collapsed macro groups become compact bars
- UI3-SEM-001: analysis hero values carry explicit unit tags
- UI3-PERF-001: derivatives warming shell has stage semantics
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STRATEGY_INDEX = (ROOT / "app/static/pages/strategy/index.js").read_text(encoding="utf-8")
RENDER_RANKED = (ROOT / "app/static/pages/strategy/renderScanRanked.js").read_text(encoding="utf-8")
RENDER_MATRIX = (ROOT / "app/static/pages/strategy/renderScanMatrix.js").read_text(encoding="utf-8")
MONITORING = (ROOT / "app/static/pages/monitoring.js").read_text(encoding="utf-8")
ANALYSIS = (ROOT / "app/static/pages/analysis.js").read_text(encoding="utf-8")
BTC_DERIVATIVES = (ROOT / "app/static/pages/btc_derivatives.js").read_text(encoding="utf-8")
DOM = (ROOT / "app/static/core/dom.js").read_text(encoding="utf-8")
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
    assert "暂无符合条件的机会" in RENDER_RANKED
    assert "statusParts.join" in RENDER_RANKED
    assert "点击矩阵查看各周期依据" in RENDER_RANKED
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
    assert "summaryMatrix = appState.instruments.flatMap" in STRATEGY_INDEX
    assert '|| { cache_state: "missing" }' in STRATEGY_INDEX
    assert "summarizeMatrixCells(summaryMatrix)" in STRATEGY_INDEX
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
    assert "job.phase.slice(9).toUpperCase()" in STRATEGY_INDEX
    assert '[...parts, tail].filter(Boolean).join(" · ")' in STRATEGY_INDEX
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
    assert "正在扫描机会…" in STRATEGY_INDEX


def test_copy001_status_line_css_defined() -> None:
    assert ".scan-status-line {" in STYLES


# ---------------------------------------------------------------------------
# UI3-HIER-001: 监控摘要层级（结论升权 / 占位降权）
# ---------------------------------------------------------------------------


def test_hier001_summary_precedes_snapshot_footer() -> None:
    """结论留在正文；快照信息置底，不恢复已删除的重复 KPI 卡。"""
    dashboard = MONITORING.split("function renderDashboard(data)", 1)[1].split(
        "const MONITORING_SECTION_IDS", 1
    )[0]
    assert dashboard.index("renderMacroPanel(data, macro)") < dashboard.index(
        "renderTerminalSummary(data)"
    )
    assert dashboard.index("renderMacroIndicatorGrid(macro)") < dashboard.index(
        '<footer id="monitoring-topbar"'
    )
    assert 'class="monitoring-topbar-item' not in MONITORING
    assert 'data-tier="coverage"' not in MONITORING
    assert "数据置信度" not in MONITORING


def test_hier001_placeholder_votes_demoted() -> None:
    """终端摘要占位格必须降权：is-placeholder class + 后端一致的判定条件。"""
    assert "is-placeholder" in MONITORING
    # 判定与后端语义一致: impact=unknown 或显式占位状态文本
    assert 'item.impact === "unknown"' in MONITORING
    assert '"数据不足", "待确认", "状态待确认"' in MONITORING
    assert ".terminal-summary-vote.is-placeholder" in STYLES
    assert ".terminal-summary-vote.is-placeholder .status-chip" in STYLES


# ---------------------------------------------------------------------------
# UI3-DEN-001: 监控折叠组紧凑化
# ---------------------------------------------------------------------------


def test_den001_collapsed_groups_are_compact_bars() -> None:
    """收起态宏观组必须是单行紧凑条：隐藏 eyebrow + 计数 chip + 紧凑 padding。"""
    assert "macro-group-count" in MONITORING, (
        "collapsed group bar must show the member count for zero-information rows"
    )
    assert ".macro-indicator-group.is-collapsed .eyebrow" in STYLES
    assert ".macro-indicator-group.is-collapsed .section-head > div" in STYLES
    assert ".macro-group-count" in STYLES


# ---------------------------------------------------------------------------
# UI3-SEM-001: 分析页 hero 量纲区分
# ---------------------------------------------------------------------------


def test_sem001_magnitude_formatter_shared() -> None:
    """dom.js 必须提供亿/万量级格式化（OBV 类原始量专用）。"""
    assert "export function formatMagnitude" in DOM
    assert "1e8" in DOM and "亿" in DOM and "万" in DOM


def test_sem001_all_signal_cards_carry_unit_tags() -> None:
    """9 张信号卡的 hero 必须带显式量纲标注。"""
    assert ANALYSIS.count("unit: ") >= 9, (
        "every analysis signal card must declare its 量纲 (unit tag)"
    )
    # 价格/分数/原始量三类量纲必须可区分
    assert "价格 · USDT" in ANALYSIS
    assert "0–100 水平分" in ANALYSIS
    assert "累计收盘方向量" in ANALYSIS
    # OBV 不再输出 14 位原始整数
    assert "formatMagnitude(analysis.obvValues.at(-1))" in ANALYSIS
    # 渲染模板必须包含 unit 槽位
    assert 'class="signal-unit"' in ANALYSIS
    assert '[".signal-unit", item.unit || ""]' in ANALYSIS


def test_sem001_unit_tag_css_defined() -> None:
    assert ".signal-unit {" in STYLES


# ---------------------------------------------------------------------------
# UI3-PERF-001: 衍生品 warming 状态语义
# ---------------------------------------------------------------------------


def test_perf001_warming_shell_with_stage_semantics() -> None:
    """冷缓存 warming 必须渲染阶段面板而非仅 hero 卡。"""
    assert "function renderWarmingShell" in BTC_DERIVATIVES
    assert "btc-warming-panel" in BTC_DERIVATIVES
    assert "btc-warming-stage" in BTC_DERIVATIVES
    # 三组真实证据组件必须被点名
    assert "期货与永续证据" in BTC_DERIVATIVES
    assert "期权链证据" in BTC_DERIVATIVES
    assert "保护成本" in BTC_DERIVATIVES
    # The shared loading path clears old charts and bounds polling. A timing
    # promise in the heading cannot prove either behavior.
    assert "正在更新 BTC 衍生品" in BTC_DERIVATIVES
    assert 'role="status" aria-live="polite"' in BTC_DERIVATIVES
    assert "setRoot(working ? renderWarmingShell()" in BTC_DERIVATIVES
    assert BTC_DERIVATIVES.count("hideDashboard(true)") >= 2
    assert "attempt < 80" in BTC_DERIVATIVES
    assert 'throw new Error("刷新任务等待超时")' in BTC_DERIVATIVES
    assert BTC_DERIVATIVES.count("await waitForRefreshJob(receipt, controller.signal)") >= 2
    assert "await renderCurrentDashboard(" in BTC_DERIVATIVES
    hero_only_shell = 'renderHero({ banner: statusBanner("正在读取衍生品快照", "loading") })'
    assert hero_only_shell not in BTC_DERIVATIVES, "hero-only warming shell must not come back"


def test_perf001_warming_shell_css_defined() -> None:
    assert ".btc-warming-panel {" in STYLES
    assert ".btc-warming-stage {" in STYLES
    assert ".btc-warming-stage .shimmer-bar" in STYLES
