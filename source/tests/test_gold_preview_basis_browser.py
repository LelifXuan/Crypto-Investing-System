"""黄金「建议执行」必须交代执行参考价来源（2026-11-16 时间口径修复）。

复现 session-handoff-20261111.md 优先项 2 的构造场景：注入「旧快照 + EXECUTE」
响应时，页面曾同时显示「旧数据」与「建议执行 500 USD」且无任何解释。修复后：
- execution_price_basis=daily_bar_preview（仅靠日线决策窗口放行）→ 建议卡
  必须带「按最近日线预览价评估；执行前请核对实时报价与费用」提醒；
- execution_price_basis=live_quote（TTL 内实时观测）→ 不得误挂预览提醒。
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime

from playwright.sync_api import expect, sync_playwright
from test_gold_direction_card import LONG_PAYLOAD, _route_gold

PREVIEW_NOTE = "按最近日线预览价评估；执行前请核对实时报价与费用。"


def _payload_with_basis(basis: str, observed_at: str) -> dict:
    payload = copy.deepcopy(LONG_PAYLOAD)
    payload["execution_price_basis"] = basis
    payload["snapshot"]["observed_at"] = observed_at
    # count>0 才会渲染真实图表网格（含 data-availability 与水印）；
    # 空序列走空态分支，不带可用性属性。
    payload["chart_series_or_chart_token"] = {
        "snapshot_id": "gfixture",
        "path": "/api/v1/gold/workbench/charts/gfixture",
        "count": 28,
    }
    return payload


_CANDLE_ROWS = [
    {
        "ts_open": f"2026-06-{i + 1:02d}T00:00:00+00:00",
        "open": str(100 + i),
        "high": str(101 + i),
        "low": str(99 + i),
        "close": str(100 + i),
        "volume": "42",
    }
    for i in range(28)
]


def test_stale_snapshot_with_preview_basis_carries_realtime_price_reminder(base_url, tmp_path):
    """旧快照 + EXECUTE + daily_bar_preview：提醒可见，建议不再裸奔。"""
    payload = _payload_with_basis("daily_bar_preview", "2026-10-11T02:00:00+00:00")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/v1/**", lambda route: route.fulfill(json={}))
            _route_gold(page, payload)
            page.route(
                "**/api/v1/gold/workbench/charts/**",
                lambda route: route.fulfill(json={"candles": _CANDLE_ROWS}),
            )
            response = page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            assert response.status == 200
            note = page.locator(".gold-recommend-note")
            expect(note).to_contain_text("核对实时报价")
            expect(page.locator(".gold-recommend-row")).to_contain_text("建议执行")
            # 旧快照一侧的降级仍要存在（可用性口径：36 天前的观测只能是 stale）
            expect(page.locator(".gold-chart-grid")).to_have_attribute("data-availability", "stale")
            expect(page.locator(".gold-chart-stale-banner")).to_contain_text("不代表当前判断")
            page.screenshot(path=str(tmp_path / "gold-preview-basis.png"), full_page=True)
            assert not errors
        finally:
            browser.close()


def test_live_quote_basis_has_no_preview_reminder(base_url):
    """TTL 内实时观测（live_quote）：不得误挂预览提醒。"""
    observed = datetime.now(UTC).isoformat()
    payload = _payload_with_basis("live_quote", observed)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/api/v1/**", lambda route: route.fulfill(json={}))
            _route_gold(page, payload)
            page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
            expect(page.locator(".gold-recommend-row")).to_contain_text("建议执行")
            assert page.locator(".gold-recommend-note").count() == 0
            assert not errors
        finally:
            browser.close()
