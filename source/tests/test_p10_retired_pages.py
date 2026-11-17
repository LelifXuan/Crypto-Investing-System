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
        "btc-derivatives",
        "knowledge-base",
        "market-context",
        "trading-workspace",
        "trading-workspace-traditional",
    ):
        assert f'data-page-link="{page_id}"' in template, f"保留页 {page_id} 入口缺失"
