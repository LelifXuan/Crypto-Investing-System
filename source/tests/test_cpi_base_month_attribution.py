"""CPI 同比基期缺口的归因（Codex 复核 T03 返修项，2026-11-21）。

## 唯一正确的归因

2026 年 9 月同比 ``3.7377%`` 是真实值（``CPIAUCNS 2026-09 / 2025-09``）。10 月
同比**算不出来**，因为 **2025 年 10 月的全项目 CPI 指数从未发布**——BLS 因 2025
年拨款中断未发布该月数据（见 https://www.bls.gov/bls/2025-lapse-revised-release-dates.htm），
整条序列在该月留空。

这不是：
- 本机抓取失败（同一请求前后月份都有值）；
- 缺 API Key（补 Key 也不会让一个未发布的月份出现）；
- 程序把有值当缺值（``cpi_year_ago_month_missing`` 正是基期缺失的稳定 reason code）。

保留缺口、按缺数显示、不补造（C54）。这些断言固定住"原因是什么"，防止报告或
页面文案再次漂移成"FRED 缺值 / 需要配置 BLS Key"。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CPI = (ROOT / "app/services/macro/cpi.py").read_text(encoding="utf-8")


def test_missing_base_month_has_a_stable_reason_code():
    """基期缺失必须是显式原因码，不能静默跳过或填 0。"""
    assert 'raise ValueError("cpi_year_ago_month_missing")' in CPI
    # 基期按"同月去年"精确匹配，不允许拿邻近月份顶替
    assert "base = latest.replace(year=latest.year - 1)" in CPI
    assert "if base not in values:" in CPI


def test_gap_is_not_filled_with_a_neighbouring_month():
    """不得用相邻月份近似基期——那会发明一个来源从未发布的数字。"""
    body = CPI.split("base = latest.replace(year=latest.year - 1)", 1)[1].split("return", 1)[0]
    assert "base.month - 1" not in body
    assert "timedelta(" not in body


def test_yoy_formula_is_unchanged_and_declares_nsa():
    """公式与季节调整口径必须显式，便于核对 3.7377% 这类值。"""
    assert '"formula_version": CONTRACT' in CPI
    assert '"seasonal_adjustment": "NSA"' in CPI


def test_report_attributes_gap_to_source_not_credentials():
    """交付报告必须把原因写成来源侧未发布，并明确补 Key 无用。"""
    report = (ROOT / "reports/r1-t02-20261120/REPORT.md").read_text(encoding="utf-8")
    assert "2025 年 10 月全项目 CPI" in report
    assert "补 Key 也不会让 10 月同比出现" in report
    assert "2025-lapse-revised-release-dates.htm" in report
    # 旧错误结论只能在「更正」段落里被引述，不能作为结论单独成立
    for line in report.splitlines():
        if "CPI 同比基期缺口已消解" in line:
            assert "错" in line, f"错误结论未被更正: {line.strip()}"
