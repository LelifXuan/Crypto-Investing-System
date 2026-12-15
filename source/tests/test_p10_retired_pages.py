"""P10 旧页退役守卫：7 页 307 到替代面，侧栏无入口，3 页保留。

退役：research-page/strategy-page/monitoring-page/dashboard →
  /crypto 或 /context；macro-calendar/market-events → /context；
  ashare-etf/etf-page → /crypto；gold-allocation → /traditional。
保留：indicators/structure/btc-derivatives（独立计算未全迁）+ knowledge（保护）。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RETIRED = {
    "/macro-calendar-page": "/context",
    "/research-page": "/crypto",
    "/market-events-page": "/context",
    "/monitoring-page": "/context",
    "/dashboard": "/context",
    "/strategy-page": "/crypto",
    "/ashare-etf-page": "/crypto",
    "/etf-page": "/crypto",
    "/gold-allocation-page": "/traditional",
}


def test_retired_pages_redirect_to_replacement() -> None:
    router = (ROOT / "app/web/router.py").read_text(encoding="utf-8")
    for path, target in RETIRED.items():
        block = router.split(f'@web_router.get("{path}")', 1)[1].split("@web_router.get", 1)[0]
        assert "RedirectResponse" in block, f"{path} 必须显式重定向"
        assert f'url="{target}"' in block, f"{path} 必须重定向到 {target}"
        assert "render_page" not in block, f"{path} 不得再渲染旧页"


def test_retired_pages_have_no_sidebar_entry() -> None:
    template = (ROOT / "app/templates/page.html").read_text(encoding="utf-8")
    for page_id in (
        "monitoring-overview",
        "research-workbench",
        "ai-strategy",
        "market-events",
        "macro-calendar",
        "gold-allocation",
        "ashare-etf",
    ):
        assert f'data-page-link="{page_id}"' not in template, f"退役页 {page_id} 不得再有侧栏入口"


def test_retained_pages_still_have_entries() -> None:
    """indicators/structure/btc-derivatives + knowledge 保留。"""
    template = (ROOT / "app/templates/page.html").read_text(encoding="utf-8")
    for page_id in (
        "market-analysis",
        "market-structure",
        "stock-analysis",
        "stock-structure",
        "traditional-analysis",
        "traditional-structure",
        "btc-derivatives",
        "knowledge-base",
        "market-context",
        "trading-workspace",
        "trading-workspace-traditional",
    ):
        assert f'data-page-link="{page_id}"' in template, f"保留页 {page_id} 入口缺失"


def test_no_browser_test_targets_a_retired_page() -> None:
    """退役页不得再有浏览器测试消费者。

    2026-11-18 技术债清偿：P10 退役 7 页时漏改了 46 个浏览器测试模块，它们继续
    import 已删除的 ``test_research_browser`` 并访问 307 后的 ``/research-page``，
    导致 ``pytest tests/`` 整体收集失败（0 测试可跑，CI 全量门禁失效）。本守卫
    防止再次引入：任何测试模块都不得间接依赖已退役页面的浏览器夹具。
    """
    retired_test_helper = "test_research_browser"
    offenders = []
    for path in sorted((ROOT / "tests").glob("*.py")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if f"from {retired_test_helper} import" in text or f"import {retired_test_helper}" in text:
            offenders.append(f"{path.name}: imports {retired_test_helper}")
    assert not offenders, (
        "以下测试模块仍依赖已退役研究页的浏览器夹具（应随 P10 一并退役）:\n  "
        + "\n  ".join(offenders)
    )


def test_retired_page_urls_are_not_used_as_browser_test_targets() -> None:
    """已退役页面不得再作为 **pytest** 浏览器测试的导航目标。

    范围只含 ``tests/test_*.py``：维护脚本（``logic_check.py``、``stress_test.py``、
    ``ui3_audit_capture.py``）另有专门的 URL 清单与门禁，不在此断言内。

    2026-11-22：上一版只拦 ``.goto``，漏掉了**侧栏点击**这一半 —— 28 个浏览器
    用例仍在等 ``data-page-link="monitoring-overview"`` / ``"gold-allocation"`` /
    ``"macro-calendar"`` / ``"ai-strategy"`` / ``"ashare-etf"``，这些入口在 P10 已从
    模板移除，于是稳定超时。现在两种导航方式一并拦截。
    """
    retired_urls = tuple(RETIRED)
    retired_page_ids = (
        "monitoring-overview",
        "research-workbench",
        "ai-strategy",
        "market-events",
        "macro-calendar",
        "gold-allocation",
        "ashare-etf",
    )
    offenders = []
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        if path.name == "test_p10_retired_pages.py":
            continue  # 本文件就是要断言这些 URL 是重定向
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "playwright" not in text:
            continue
        for line in text.splitlines():
            if ".goto" in line:
                for url in retired_urls:
                    if url in line:
                        offenders.append(f"{path.name}: goto {url}")
                        break
            for page_id in retired_page_ids:
                if f'data-page-link="{page_id}"' in line or f"data-page-link='{page_id}'" in line:
                    offenders.append(f"{path.name}: 侧栏点击 {page_id}")
                    break
    assert not offenders, (
        "以下浏览器测试仍以已退役页面为导航目标（应随 P10 一并退役）:\n  " + "\n  ".join(offenders)
    )
