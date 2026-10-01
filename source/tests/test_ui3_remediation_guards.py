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


# ---------------------------------------------------------------------------
# UI3-HIER-001: 监控摘要层级（结论升权 / 占位降权）
# ---------------------------------------------------------------------------

def test_hier001_topbar_kpi_tiers() -> None:
    """topbar KPI 必须区分结论档与覆盖度档。"""
    assert MONITORING.count('data-tier="conclusion"') == 2, (
        "宏观总分与数据置信度必须标记为 conclusion 档"
    )
    assert MONITORING.count('data-tier="coverage"') == 3, (
        "覆盖度/技术指标/宏观待补必须标记为 coverage 档"
    )
    assert '.monitoring-topbar-item[data-tier="coverage"] strong' in STYLES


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
    assert "累计量能" in ANALYSIS
    # OBV 不再输出 14 位原始整数
    assert 'formatMagnitude(analysis.obvValues.at(-1))' in ANALYSIS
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
    # 等待必须有界且自动完成，不许只挂无限 spinner
    assert "首次构建通常需要数秒；完成后自动展示" in BTC_DERIVATIVES
    # 两条 warming 路径都必须走 warming 壳
    assert BTC_DERIVATIVES.count("setRoot(renderWarmingShell(") >= 2
    hero_only_shell = 'renderHero({ banner: statusBanner("正在读取衍生品快照", "loading") })'
    assert hero_only_shell not in BTC_DERIVATIVES, (
        "hero-only warming shell must not come back"
    )


def test_perf001_warming_shell_css_defined() -> None:
    assert ".btc-warming-panel {" in STYLES
    assert ".btc-warming-stage {" in STYLES
    assert ".btc-warming-stage .shimmer-bar" in STYLES
