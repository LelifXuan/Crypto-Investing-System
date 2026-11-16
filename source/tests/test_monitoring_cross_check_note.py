"""跨页方向核验注记的浏览器契约（2026-10-11，跨页闭环）。

后端 compare_published_conclusions 的核验结论通过 terminal_summary.cross_page_check
结构化下发；canonical 结论永远以统一策略为准。

2026-11-16（FIX-2 / P1-2）：渲染入口迁入生产挂载页 `pages/monitoringHome.js`
（四态注记 + headline 防污染；四态全量与静态契约见 test_cross_page_check_render.py）。
本测试直指 /monitoring-page 生产路径，不再经 install_retained_monitoring 回放
未挂载的保留组件 pages/monitoring.js。本文件守住两条核心契约：
- conflict 态：摘要出现核验注记（.terminal-summary-cross-check），注记文案即
  核验 message，headline 不携带冲突措辞（rival verdict 不进结论）；
- aligned 态：不渲染注记（无新信息）。
"""

from __future__ import annotations

from playwright.sync_api import sync_playwright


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


def _install_routes(page, payload: dict) -> None:
    def route_api(route):
        url = route.request.url
        if "/monitoring/dashboard" in url:
            route.fulfill(status=200, json=payload)
        elif "/monitoring/macro-overview" in url:
            route.fulfill(status=200, json={})
        elif "/research/market-overview" in url:
            route.fulfill(
                status=200,
                json={"generated_at": "2026-10-11T02:00:00+00:00", "observations": []},
            )
        elif "/precompute/" in url:
            route.fulfill(status=200, json={"status": "disabled", "queued_keys": [], "tasks": []})
        else:
            route.fulfill(status=200, json={})

    page.route("**/api/v1/**", route_api)


def test_conflict_state_renders_cross_check_note(base_url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_routes(page, CONFLICT_PAYLOAD)

        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        page.wait_for_selector("#macro-home-summary .terminal-summary-cross-check", timeout=15_000)

        note = page.locator(
            "#macro-home-summary .terminal-summary-cross-check[data-check-status='conflict']"
        )
        assert note.count() == 1, "conflict 态必须渲染跨页核验注记"
        assert "方向冲突" in note.inner_text(), "注记必须携带核验 message"
        headline = page.locator("#macro-home-summary .terminal-summary-headline").inner_text()
        assert "冲突" not in headline, "rival verdict 不得进入 headline（结论以策略为准）"
        assert not errors, errors
        context.close()
        browser.close()


def test_aligned_state_renders_no_cross_check_note(base_url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_routes(page, ALIGNED_PAYLOAD)

        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")
        page.wait_for_selector("#macro-home-summary .terminal-summary-headline", timeout=15_000)
        page.wait_for_timeout(500)

        assert page.locator("#macro-home-summary .terminal-summary-cross-check").count() == 0, (
            "aligned 态无新信息，不渲染核验注记"
        )
        assert not errors, errors
        context.close()
        browser.close()
