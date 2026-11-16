"""The redundant monitoring header is replaced by a compact snapshot footer."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "app" / "static" / "pages" / "monitoring.js").read_text(encoding="utf-8")
EDITORIAL = (ROOT / "app" / "static" / "editorial.css").read_text(encoding="utf-8")


def test_duplicate_context_and_metrics_are_removed() -> None:
    assert 'class="monitoring-topbar-item' not in PAGE
    assert 'class="monitoring-metric-rail"' not in PAGE
    assert 'class="monitoring-bottom-bar"' in PAGE
    assert "监控快照可用" not in PAGE
    assert "数据已就绪" not in PAGE
    assert 'class="monitoring-governance"' not in PAGE
    assert 'class="monitoring-top-status"' not in PAGE


def test_snapshot_footer_is_compact_and_follows_main_content() -> None:
    block = PAGE[
        PAGE.index("function renderDashboard(data)") : PAGE.index("const MONITORING_SECTION_IDS")
    ]
    assert block.index("monitoring-summary-surface") < block.index("renderMacroIndicatorGrid")
    assert block.index("renderMacroIndicatorGrid") < block.index('<footer id="monitoring-topbar"')
    assert ".monitoring-bottom-bar[hidden] { display: none; }" in EDITORIAL
    assert "border-top: 1px solid var(--border-light)" in EDITORIAL
    footer = PAGE[PAGE.index("function renderBottomBar") : PAGE.index("function renderLayerChip")]
    assert "data?.snapshot_at ?? data?.updated_at" in footer
    assert "data?.source_updated_at" not in footer
    assert "data?.data_ts" not in footer
    assert "technical_indicator_count" not in footer


def test_internal_quality_is_not_presented_as_a_market_conclusion() -> None:
    for label in ("数据置信度", "宏观数据覆盖", "宏观待补"):
        assert label not in PAGE
    assert 'class="monitoring-confidence-chip"' not in PAGE
    assert 'class="terminal-summary-confidence"' not in PAGE
    assert "function macroConfidence(" not in PAGE
