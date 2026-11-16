"""P1-SEM-001 / INV-003: a heuristic evidence score must never be presented
as a calibrated probability (win rate, success probability, XX% certainty)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_strategy_renderers_do_not_show_confidence_as_percentage():
    for name in ("renderScanRanked.js", "renderTimeframeFocus.js", "renderScanMatrix.js"):
        text = (ROOT / "app/static/pages/strategy" / name).read_text(encoding="utf-8")
        assert "置信度" not in text, name
    ranked = (ROOT / "app/static/pages/strategy/renderScanRanked.js").read_text(encoding="utf-8")
    assert "证据质量 ${escapeHtml(String(Math.round(item.confidence)))}/100" in ranked
    assert "数据新鲜度、证据覆盖与信号一致性" in ranked
    focus = (ROOT / "app/static/pages/strategy/renderTimeframeFocus.js").read_text(encoding="utf-8")
    assert "证据质量 ${escapeHtml(confidence)}/100" in focus
    assert "`${score(node.confidence)}%`" not in focus


def test_matrix_gate_label_references_evidence_quality():
    text = (ROOT / "app/static/pages/strategy/renderScanMatrix.js").read_text(encoding="utf-8")
    assert 'confidence_below_gate: "证据质量未达门槛"' in text


def test_scan_item_declares_confidence_semantics():
    text = (ROOT / "app/services/strategy_unified/opportunity_scanner.py").read_text(
        encoding="utf-8"
    )
    assert 'confidence_kind: str = "evidence_quality"' in text
    assert "confidence_is_probability: bool = False" in text


def test_decision_audit_payload_declares_confidence_semantics():
    text = (ROOT / "app/services/strategy_unified/unified_service.py").read_text(encoding="utf-8")
    assert text.count('"confidence_is_probability": False') >= 2


def test_knowledge_term_states_non_probability_semantics():
    from test_knowledge_catalog import _load_knowledge_sections

    items = {
        item["id"]: item for section in _load_knowledge_sections() for item in section["items"]
    }
    # Retired score labels still resolve to the maintained explanation.
    assert items["confidence_label"]["display_mode"] == "hidden"
    assert items["confidence_label"]["redirect_to"] == "evidence_quality"
    assert "不是经过历史校准的胜率" in items["evidence_quality"]["risk_note"]
