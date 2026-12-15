from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
DOM = (STATIC / "core" / "dom.js").read_text(encoding="utf-8")
MAIN = (STATIC / "main.js").read_text(encoding="utf-8")
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
EDITORIAL = (STATIC / "editorial.css").read_text(encoding="utf-8")
# 2026-08-27: token-ownership cleanup moved route motion tokens (--dur-route-*)
# and skeleton-related selectors into editorial.css. The browser sees the
# concatenation, so CSS-level assertions look at CSS_STACK, while negative
# assertions ("must not contain X") still scan styles.css alone because that
# is the *legacy* file where stale selectors would live if re-introduced.
CSS_STACK = STYLES + "\n" + EDITORIAL
ANALYSIS = (STATIC / "pages" / "analysis.js").read_text(encoding="utf-8")
STRUCTURE = (STATIC / "pages" / "structure.js").read_text(encoding="utf-8")
EVENTS = (STATIC / "pages" / "market_events.js").read_text(encoding="utf-8")
BTC_DERIVATIVES = (STATIC / "pages" / "btc_derivatives.js").read_text(encoding="utf-8")
ETF = (STATIC / "pages" / "ashare_etf.js").read_text(encoding="utf-8")
GOLD = (STATIC / "pages" / "gold_v5.js").read_text(encoding="utf-8")


def test_reveal_stagger_is_bounded_and_cleans_repeated_runs() -> None:
    assert "const revealStates = new WeakMap();" in DOM
    assert "stepMs = 28" in DOM
    assert "maxPhases = 6" in DOM
    assert "durationMs = 180" in DOM
    assert "clearRevealState(container);" in DOM
    assert 'item.removeAttribute("data-stagger-item")' in DOM
    assert 'item.style.removeProperty("--stagger-delay")' in DOM
    assert "Math.min(index, lastPhase) * stepMs" in DOM


def test_route_handoff_never_starts_from_a_blank_frame() -> None:
    assert "revealStagger(pageRoot);" in MAIN
    assert "--dur-route-enter: 160ms" in CSS_STACK
    assert "from { opacity: 0.55; transform: translateY(3px); }" in CSS_STACK
    assert "from { opacity: 0; transform: translateY(4px); }" not in STYLES


def test_skeletons_join_a_document_wide_negative_phase() -> None:
    assert "export function skeletonPhaseStyle" in DOM
    assert "performance.now()" in DOM
    assert "--skeleton-delay: -${Math.round(elapsed)}ms" in DOM
    assert "skeletonPhaseStyle(-i, { periodMs: 2400, stepMs: 70 })" in DOM
    assert "animation-delay: var(--skeleton-delay, 0ms)" in CSS_STACK
    assert "--candle-index" not in STYLES


def test_key_pages_reveal_only_when_async_content_lands() -> None:
    # V2.3: Workbench refreshes do not replay whole-panel entrance effects.
    # Analysis decorates existing leaf nodes and skips unchanged chart data.
    assert "workbench.chartConfig(key, config)" in ANALYSIS
    assert "if (!prepared) continue;\n    renderChart(key, canvas, prepared);" in ANALYSIS
    assert 'revealStagger(canvas.closest(".chart-wrap"))' not in ANALYSIS
    # Structure: the reveal fires only AFTER the async bundle lands, never
    # from a cached quick repaint (that path renders without staggering).
    network_render = STRUCTURE.index("renderFromBundle(bundle, { fromRead: true });")
    initial = STRUCTURE.index("if (!previous) {", network_render)
    reveal = STRUCTURE[initial:].split("}", 1)[0]
    assert "revealStagger(chartPanel);" in reveal
    assert "revealStagger(summaryPanel);" in reveal
    assert STRUCTURE.count("revealStagger(chartPanel)") == 1
    assert STRUCTURE.count("revealStagger(summaryPanel)") == 1

    assert EVENTS.count('revealStagger(document.getElementById("events-feed")') == 2
    assert "calc(var(--event-row) * 28ms)" in EDITORIAL
    assert "calc(var(--event-row) * 35ms)" not in EDITORIAL

    # 2026-10-11（加载归因批）：渲染尾部抽成 renderCurrentDashboard（SWR
    # 切页立即重绘复用同一函数），图表渲染先于 reveal 的顺序守卫随结构
    # 迁移到该函数内，语义不变。
    render_current = BTC_DERIVATIVES.index("async function renderCurrentDashboard")
    chart_render = BTC_DERIVATIVES.index("  renderCharts();", render_current)
    dashboard_reveal = BTC_DERIVATIVES.index("  revealInitialDashboard();", render_current)
    assert chart_render < dashboard_reveal
    assert "let initialDashboardRevealPlayed = false;" in BTC_DERIVATIVES
    assert "initialDashboardRevealPlayed = true;" in BTC_DERIVATIVES

    load_quotes = ETF.index("async function loadQuotes")
    plan_ready = ETF.index("    await planRebalance();", load_quotes)
    content_reveal = ETF.index("  revealInitialEtfContent();", load_quotes)
    assert plan_ready < content_reveal
    assert 'selector: ":scope > section:not(#etf-equity-curve)"' in ETF
    assert "initialEquityRevealPlayed = true;" in ETF

    # 2026-11-11：调用签名随 SWR 立即重绘批扩展为
    # renderGoldCharts(data, version, signal, forceChart)。本测试验证的是
    # 「图表渲染先于 reveal」的顺序契约，与该函数参数个数无关，故同步字面量。
    _gold_chart_call = "      await renderGoldCharts(data, version, signal, forceChart);"
    gold_chart_render = GOLD.index(_gold_chart_call)
    gold_reveal = GOLD.index("      revealStagger(root);")
    assert gold_chart_render < gold_reveal
    assert (
        "if (!initialGoldRevealPlayed && isActiveLoad(version, signal))"
        in GOLD[gold_chart_render:gold_reveal]
    )
    assert "setRoot(renderGoldLoading());" in GOLD
    assert "正在接入黄金配置数据" in GOLD
    assert "phaseGoldLoadingSkeleton();" in GOLD


def test_reduced_motion_uses_stable_end_states() -> None:
    reduced = STYLES[STYLES.index("@media (prefers-reduced-motion: reduce)") :]
    assert ".loading-pulse" in reduced
    assert "[data-stagger-item]" in reduced
    assert "animation: none !important" in reduced
    assert "opacity: 1 !important" in reduced
    assert "transform: none !important" in reduced
