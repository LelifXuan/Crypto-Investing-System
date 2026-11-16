"""Static guards for the shared button hierarchy and page-guide interaction."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EDITORIAL = (ROOT / "app" / "static" / "editorial.css").read_text(encoding="utf-8")
GUIDE = (ROOT / "app" / "static" / "ui" / "pageGuideFab.js").read_text(encoding="utf-8")


def test_shared_button_typography_has_one_action_scale() -> None:
    assert ":where(button, .btn, .primary-button" in EDITORIAL
    assert "font-size: 14px;" in EDITORIAL
    assert "font-weight: 600;" in EDITORIAL
    assert ".primary-button.compact" in EDITORIAL
    assert "min-height: 38px;" in EDITORIAL


def test_reading_pages_have_no_manual_maintenance_actions() -> None:
    pages = ROOT / "app/static/pages"
    controls = {
        "analysis.js": "analysis-refresh",
        "btc_derivatives.js": "btc-refresh",
        "structure.js": "structure-refresh",
        "market_events.js": "events-refresh",
        "macro_calendar.js": "macro-sync-button",
        "gold_v5.js": "gold-refresh",
        "ashare_etf.js": "etf-refresh-button",
        "monitoringHome.js": "monitoring-refresh",
        "strategy/index.js": "strategy-scan-refresh",
    }
    for filename, control in controls.items():
        source = (pages / filename).read_text(encoding="utf-8")
        assert f'id="{control}"' not in source
    research = (pages / "research/view.js").read_text(encoding="utf-8")
    assert 'data-research-action="refresh"' not in research
    detail = (pages / "strategy/renderDetailPanel.js").read_text(encoding="utf-8")
    for control in (
        "strategy-detail-rebuild",
        "strategy-evidence-refresh",
        "strategy-generate-detail",
    ):
        assert f'id="{control}"' not in detail


def test_page_guide_has_fixed_header_and_outside_dismissal() -> None:
    assert "page-guide-panel-head" in GUIDE
    assert "page-guide-scroll-body" in GUIDE
    assert "page-guide-close" not in GUIDE
    assert 'document.addEventListener("pointerdown", handleOutsidePointer, true)' in GUIDE
    assert 'document.addEventListener("keydown", handleKeydown)' in GUIDE
    assert 'event.key === "Escape"' in GUIDE
    assert "grid-template-rows: auto minmax(0, 1fr)" in EDITORIAL
    assert ".page-guide-scroll-body" in EDITORIAL
    assert "overflow-y: auto" in EDITORIAL
