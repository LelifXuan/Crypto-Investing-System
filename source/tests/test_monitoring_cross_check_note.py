"""跨页方向核验注记的浏览器契约（2026-10-11，跨页闭环）。

后端 compare_published_conclusions 的核验结论通过 terminal_summary.cross_page_check
结构化下发；canonical 结论永远以统一策略为准。本测试验证前端渲染契约：
- conflict 态：摘要卡出现核验注记（.terminal-summary-cross-check），
  注记文案即核验 message，headline 不携带冲突措辞（rival verdict 不进结论）；
- aligned 态：不渲染注记（无新信息）。
"""

from __future__ import annotations

from playwright.sync_api import sync_playwright
from retained_monitoring_component import install_retained_monitoring


def _dashboard_payload(*, status: str, message: str, monitoring_bias: str) -> dict:
    return {
        "instrument_id": "btc-usdt-perp",
        "timeframe": "1d",
        "status": "ready",
        "cache_state": "fresh",
        "freshness_state": "fresh",
        "source_age_seconds": 3,
        "refresh_enqueued": False,
        "refresh_task_key": None,
        "snapshot_at": "2026-10-11T02:00:00+00:00",
        "data_ts": "2026-10-11T02:00:00+00:00",
        "source_updated_at": "2026-10-11T02:00:00+00:00",
        "expires_at": "2026-10-11T02:20:00+00:00",
        "source_version": "v3",
        "cost_ms": 12,
        "refreshed": False,
        "status_message": "监控快照可用",
        "macro_overview": None,
        "technical_observations": [],
        "technical_indicator_count": 0,
        "alert_events": [],
        "cross_asset": [],
        "source_status": {},
        "terminal_summary": {
            "regime": "强趋势偏多",
            "bias": monitoring_bias,
            "confidence": 72,
            "headline": "BTC 技术面偏多。",
            "module_scores": {},
            "range_state": "NONE",
            "canonical_timeframe": "1d",
            "canonical_timeframe_label": "日线",
            "strategy_implication": "统一策略的交易许可以详情页为准。",
            "pending_strategy": False,
            "trade_decision": {"side": "SHORT", "permission": "conditional"},
            "main_conflict": message if status == "conflict" else None,
            "cross_page_check": {
                "status": status,
                "message": message,
                "instrument_id": "btc-usdt-perp",
                "timeframe": "1d",
                "monitoring_direction": "LONG",
                "strategy_direction": "SHORT",
                "strategy_snapshot_id": "btc-usdt-perp:fixture",
            },
        },
    }


CONFLICT_PAYLOAD = _dashboard_payload(
    status="conflict",
    message=(
        "btc-usdt-perp 1d 监控技术面偏多，同周期统一策略却为做空；"
        "两页方向冲突，暂停全局方向性结论。"
    ),
    monitoring_bias="偏多",
)
ALIGNED_PAYLOAD = _dashboard_payload(
    status="aligned",
    message="监控技术面与统一策略同周期方向一致；交易权限仍以统一策略为准。",
    monitoring_bias="偏空",
)


def test_conflict_state_renders_cross_check_note(base_url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1600})
        page = context.new_page()
        install_retained_monitoring(page)

        def fulfill_dashboard(route):
            route.fulfill(status=200, json=CONFLICT_PAYLOAD)

        page.route("**/api/v1/monitoring/dashboard**", fulfill_dashboard)
        page.route(
            "**/api/v1/monitoring/macro-overview**", lambda r: r.fulfill(status=200, json={})
        )
        page.route("**/api/v1/precompute/**", lambda r: r.fulfill(status=200, json={"tasks": []}))
        page.route(
            "**/api/v1/strategy/scan**",
            lambda r: r.fulfill(
                status=200,
                json={
                    "scanned_at": "2026-10-11T02:00:00+00:00",
                    "instruments": [],
                    "timeframes": ["1w", "1d", "4h"],
                    "matrix": [],
                    "ranked": [],
                    "cache_meta": {"source": "fixture"},
                },
            ),
        )
        page.route("**/api/v1/market-events/**", lambda r: r.fulfill(status=200, json={}))
        page.route("**/api/v1/macro/**", lambda r: r.fulfill(status=200, json={}))
        page.route("**/api/v1/market-prices/**", lambda r: r.fulfill(status=200, json=None))

        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        page.wait_for_selector(".terminal-summary-card", timeout=15_000)

        note = page.locator(".terminal-summary-cross-check[data-check-status='conflict']")
        assert note.count() == 1, "conflict 态必须渲染跨页核验注记"
        assert "方向冲突" in note.inner_text(), "注记必须携带核验 message"
        headline = page.locator(".terminal-summary-headline").inner_text()
        assert "冲突" not in headline, "rival verdict 不得进入 headline（结论以策略为准）"
        context.close()
        browser.close()


def test_aligned_state_renders_no_cross_check_note(base_url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1600})
        page = context.new_page()
        install_retained_monitoring(page)

        def fulfill_dashboard(route):
            route.fulfill(status=200, json=ALIGNED_PAYLOAD)

        page.route("**/api/v1/monitoring/dashboard**", fulfill_dashboard)
        page.route(
            "**/api/v1/monitoring/macro-overview**", lambda r: r.fulfill(status=200, json={})
        )
        page.route("**/api/v1/precompute/**", lambda r: r.fulfill(status=200, json={"tasks": []}))
        page.route(
            "**/api/v1/strategy/scan**",
            lambda r: r.fulfill(
                status=200,
                json={
                    "scanned_at": "2026-10-11T02:00:00+00:00",
                    "instruments": [],
                    "timeframes": ["1w", "1d", "4h"],
                    "matrix": [],
                    "ranked": [],
                    "cache_meta": {"source": "fixture"},
                },
            ),
        )
        page.route("**/api/v1/market-events/**", lambda r: r.fulfill(status=200, json={}))
        page.route("**/api/v1/macro/**", lambda r: r.fulfill(status=200, json={}))
        page.route("**/api/v1/market-prices/**", lambda r: r.fulfill(status=200, json=None))

        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        page.wait_for_selector(".terminal-summary-card", timeout=15_000)
        page.wait_for_timeout(500)

        assert page.locator(".terminal-summary-cross-check").count() == 0, (
            "aligned 态无新信息，不渲染核验注记"
        )
        context.close()
        browser.close()
