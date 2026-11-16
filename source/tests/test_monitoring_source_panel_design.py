"""Source diagnostics stay in backend metadata rather than the monitoring UI."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "app" / "static" / "pages" / "monitoring.js").read_text(encoding="utf-8")


def test_monitoring_has_no_source_diagnostic_ledger_or_missing_data_panels():
    for token in (
        "SOURCE_STATUS_META",
        "renderGovernanceLedger",
        "monitoring-governance",
        "monitoring-missing-bar",
        "macro-hidden-details",
        "缺数据原因",
        "未获取指标",
        "API未配置",
    ):
        assert token not in PAGE


def test_total_outage_has_local_availability_feedback_not_a_market_judgement():
    assert 'macro?.status === "unavailable"' in PAGE
    assert "宏观快照暂不可用" in PAGE
    assert "宏观证据不足" not in PAGE
    assert 'id="monitoring-refresh"' in PAGE
