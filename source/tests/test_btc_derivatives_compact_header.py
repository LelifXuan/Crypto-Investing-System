from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE_JS = ROOT / "app" / "static" / "pages" / "btc_derivatives.js"
EDITORIAL_CSS = ROOT / "app" / "static" / "editorial.css"


def test_derivatives_header_precedes_charts_and_options_own_their_controls() -> None:
    # Directional overview precedes charts. Expiry belongs to the options
    # heading; comparison tables must not separate it from the four charts.
    source = PAGE_JS.read_text(encoding="utf-8")
    # isolate the page shell template (its literal markup anchor) so these
    # are CALL positions, not function definitions
    shell_start = source.index('<div class="btc-derivatives-page">')
    shell = source[shell_start : shell_start + 2500]
    assert shell.index("renderDirectionalOverview()") < shell.index("renderSummarySection()")
    assert shell.index("renderSummarySection()") < shell.index("renderChartSections()")
    assert "renderChartToolbar()" not in source
    assert "renderMaturityLadder()" not in shell
    section_start = source.index("function renderChartSections()")
    section_end = source.index("function renderFuturesTable()", section_start)
    options = source[section_start:section_end]
    assert options.index("optionsScopeControls()") < options.index("${chartParts}")
    assert options.index("${chartParts}") < options.index("renderMaturityLadder()")
    assert "renderWorkbenchEvidenceRail()" not in shell
    assert 'id="btc-open-summary-evidence"' not in source


def test_derivatives_header_removes_stacked_card_weight() -> None:
    css = EDITORIAL_CSS.read_text(encoding="utf-8")

    assert 'body[data-page="btc-derivatives"] .btc-cockpit-header' in css
    assert "min-height: 0;" in css
    assert "padding: 13px 18px 12px;" in css
    assert "padding: 11px 18px 12px;" in css
