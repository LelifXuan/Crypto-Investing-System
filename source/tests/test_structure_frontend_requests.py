from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STRUCTURE_PAGE = PROJECT_ROOT / "app" / "static" / "pages" / "structure.js"


def test_structure_page_uses_bundle_as_primary_data_source() -> None:
    source = STRUCTURE_PAGE.read_text(encoding="utf-8", errors="ignore")
    assert "api.getStructureBundle" in source
    assert "api.getStructureSnapshot" not in source
    assert "api.getStructureEvents" not in source
    assert "api.getStructureAlerts" not in source
    assert "api.getStructureDiagnostics" not in source


def test_structure_page_local_filters_only_rerender() -> None:
    source = STRUCTURE_PAGE.read_text(encoding="utf-8", errors="ignore")
    # 2026-07-30: native <select> was replaced with mountDropdown; local filter
    # onChange handlers now call renderFromBundle(state.bundle) instead of
    # listening to "change" events.
    assert 'data-dropdown-id="structure-system"' in source
    assert 'data-dropdown-id="structure-confidence"' in source
    assert 'data-dropdown-id="structure-viewmode"' in source
    assert source.count("renderFromBundle(state.bundle);") >= 3


def test_structure_page_displays_evidence_before_tracking_background_analysis() -> None:
    source = STRUCTURE_PAGE.read_text(encoding="utf-8")
    flow = source[source.index("function loadData({ forceRefresh") :]
    assert flow.index("display(bundle);") < flow.index("await waitForPrecomputeTask(")
    assert "refresh_task_key" in flow
    assert 'candidates: ["structure"]' in flow
    assert "api.refreshStructure(" not in source
    assert "force: true" in flow
    assert "activeController?.abort();" in flow
    assert "signal: signal" in flow


def test_structure_page_automatic_read_tracks_job_and_keeps_data() -> None:
    source = STRUCTURE_PAGE.read_text(encoding="utf-8")
    assert 'id="structure-refresh"' not in source
    assert "mountAutomaticRead" in source
    assert "force: forceRefresh || background" in source
    assert "waitForPrecomputeTask" in source
    assert "bundles.has(requestKey)" in source
    assert "setTimeout(r, 3000)" not in source
