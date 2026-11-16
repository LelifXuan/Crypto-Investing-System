from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MONITORING = (ROOT / "app/static/pages/monitoring.js").read_text(encoding="utf-8")
BTC = (ROOT / "app/static/pages/btc_derivatives.js").read_text(encoding="utf-8")


def test_page_lifetimes_keep_btc_state_and_monitoring_cancellation() -> None:
    assert "createWorkbenchState" not in BTC
    assert "interactionController?.abort()" in BTC
    assert "observeChartsForPage" in BTC
    assert "{ signal }" in BTC
    assert "createWorkbenchState" not in MONITORING
    assert "mountInspector" not in MONITORING
    assert "pageController?.abort()" in MONITORING
    assert "activeController?.abort()" in MONITORING
    assert "previousMetricValues.clear()" in MONITORING
    assert "metricRegistry.clear()" in MONITORING


def test_linked_selection_and_read_only_metrics_use_explicit_ids() -> None:
    assert "DATASET_INSPECTION_MAP" not in BTC
    assert "data-workbench-selectable" not in BTC
    assert 'metricAttrs("monitoring:macro", score' in MONITORING
    assert 'data-monitoring-metric="${escapeHtml(id)}"' in MONITORING
    assert "data-workbench-selectable" not in MONITORING


def test_missing_market_facts_remain_missing_in_cards_and_inspection_adapters() -> None:
    assert "actualMacroScore" in MONITORING
    assert "actualMacroRegime" in MONITORING
    assert (
        'return raw === null || raw === undefined || raw === "" ? null : numeric(raw)' in MONITORING
    )
    assert "score === null ? DASH" in MONITORING
    assert "value === null || value === undefined" in BTC
    assert "renderGovernanceGroup" in BTC
