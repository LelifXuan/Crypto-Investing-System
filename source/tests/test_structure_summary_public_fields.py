"""Guards the public-facing fields in the structure summary."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "app" / "static" / "pages" / "structure.js").read_text(encoding="utf-8")
EDITORIAL = (ROOT / "app" / "static" / "editorial.css").read_text(encoding="utf-8")


def test_internal_weight_template_is_not_rendered() -> None:
    render_start = PAGE.index("function renderSummary(")
    render_end = PAGE.index("\nfunction ", render_start + 1)
    block = PAGE[render_start:render_end]
    assert "权重模板" not in block
    assert "overall.weight_template" not in block


def test_generic_market_state_is_replaced_with_visible_group_evidence() -> None:
    start = PAGE.index("function renderSummary(")
    end = PAGE.index("\nfunction ", start + 1)
    block = PAGE[start:end]
    assert "structure-market-state" not in block
    assert "structure-summary-overall" not in block
    assert 'class="structure-systems-evidence"' in block
    assert "<details" not in block
    assert "mainShape?.explanation?.evidence" in block
