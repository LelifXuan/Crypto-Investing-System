"""金融配置页审查（2026-11-16）两个 P1 修复的回归守卫。

P1-1：research.css 桌面宽度隐藏 .research-hypothesis > p 时不得隐藏
      .research-horizon-notice（可解释性合同：来源失效/证据未齐的解释必须可见）。
P1-2：formatSourceAge 对 age_seconds=null 必须输出「更新时间待确认」，
      不得经 Number(null)===0 渲染成「0 秒前更新」（伪造新鲜度）。
"""

from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def test_research_horizon_notice_excluded_from_desktop_hide_rule():
    css = (STATIC / "research.css").read_text(encoding="utf8")
    assert ".research-hypothesis > p:not(.research-horizon-notice)" in css
    # 原规则不得以无排除的形式回归
    assert ".research-hypothesis > p { display:none; }" not in css.replace(" ", " ")
    assert ".research-hypothesis > p{display:none;}" not in css.replace(" ", "")


def test_gold_format_source_age_handles_null_as_unknown():
    js = (STATIC / "pages" / "gold_v5.js").read_text(encoding="utf8")
    start = js.index("function formatSourceAge")
    block = js[start : js.index("\n}", start)]
    # null/空值必须在 Number() 转换之前被拦下
    assert 'seconds == null || seconds === ""' in block
    null_guard_pos = block.index("seconds == null")
    number_pos = block.index("Number(seconds)")
    assert null_guard_pos < number_pos, "null 守卫必须先于 Number() 转换"
    assert "更新时间待确认" in block
    # 「0 秒前更新」只能由真实的 <60 秒值产生，不能是 null 的默认落点
    assert "!Number.isFinite(value) || value < 0" in block


def test_gold_format_source_age_zero_seconds_requires_real_value():
    """真实 0 秒（刚更新）仍显示「0 秒前更新」；与 null 分支互不混淆。"""
    js = (STATIC / "pages" / "gold_v5.js").read_text(encoding="utf8")
    start = js.index("function formatSourceAge")
    block = js[start : js.index("\n}", start)]
    assert "`${Math.round(value)} 秒前更新`" in block
