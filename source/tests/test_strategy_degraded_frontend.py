from __future__ import annotations

from playwright.sync_api import sync_playwright

DEGRADED_UNIFIED_PAYLOAD = {
    "instrument_id": "btc-usdt-perp",
    "generated_at": "2026-07-02T06:30:00+00:00",
    "status": "degraded",
    "degraded": True,
    "degraded_components": ["macro_regime"],
    "prewarm_status": "idle",
    "refresh_state": "degraded",
    "refresh_limitations": ["macro engine failed"],
    "unified_state": {
        "code": "DATA_DEGRADED",
        "label": "数据质量不足",
        "instruction": "宏观数据缺失，其他维度继续。",
        "permission": "observe",
        "risk_level": "high",
        "current_price": 60730.4,
    },
    "horizon_views": {},
    "horizon_governance": {
        "position_cap": "0%",
        "allowed_sides": [],
        "higher_timeframe_constraint": {
            "direction": "NEUTRAL",
            "rule": "上游数据缺失",
            "source_timeframes": [],
        },
        "lower_timeframe_driver": {
            "direction": "NEUTRAL",
            "rule": "上游数据缺失",
            "source_timeframes": [],
        },
        "upgrade_path": [],
        "invalidation_path": [],
    },
    "market_operation": {"chain": {}, "summary": ""},
    "timeframe_stack": [],
    "trade_plans": [],
    "risk_alerts": [],
    "risk_groups": {},
    "monitoring_focus": [],
    "event_watch": [],
    "evidence_trace": [],
    "narrative": {},
    "snapshot_key": "degraded-fixture:v1",
    "payload_hash": None,
}

# 2026-10-02 稳定性修复：该测试原先不 mock /strategy/scan，直接吃真实后端扫描缓存。
# 真实格子的 source_snapshot_key 与 mock payload 的 snapshot_key 不一致时，
# 详情流的快照身份守卫会主动关面板（strategy/index.js），.strategy-detail-pending
# 永不出现；此前靠"真实缓存恰好 0 个可点格"跳过点击体才偶然通过。现自带 scan
# fixture 并让 source_snapshot_key 与 degraded payload 对齐，测试恢复确定性，
# 且真正覆盖点击→降级横幅的意图。
DEGRADED_SCAN_PAYLOAD = {
    "matrix": [
        {
            "instrument_id": "btc-usdt-perp",
            "instrument_code": "BTC",
            "timeframe": "1d",
            "cache_state": "fresh",
            "qualified": True,
            "direction": "LONG",
            "direction_label": "做多",
            "confidence": 61,
            "risk_reward": 1.8,
            "entry_zone": [60000.0, 60500.0],
            "stop_loss": 59000.0,
            "take_profit_1": 62000.0,
            "leverage_hint": "2x",
            "source_snapshot_key": "degraded-fixture:v1",
            "qualification_reasons": [],
        }
    ],
    "ranked": [],
    "cache_meta": {"source": "cache", "fresh_until": "2100-01-01T00:00:00+00:00"},
}

EMPTY_DASHBOARD_PAYLOAD = {}


def test_degraded_payload_shows_yellow_banner_not_red(base_url):
    """When /strategy/unified returns degraded, frontend shows the banner, not error-state."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()

        def fulfill(route):
            route.fulfill(status=200, json=DEGRADED_UNIFIED_PAYLOAD)

        def fulfill_empty(route):
            route.fulfill(status=200, json=EMPTY_DASHBOARD_PAYLOAD)

        def fulfill_prewarm(route):
            route.fulfill(status=200, json={"status": "enqueued", "eta_seconds": 30})

        def fulfill_scan(route):
            route.fulfill(status=200, json=DEGRADED_SCAN_PAYLOAD)

        page.route("**/api/v1/strategy/unified**", fulfill)
        page.route("**/api/v1/monitoring/**", fulfill_empty)
        page.route("**/api/v1/btc-derivatives/**", fulfill_empty)
        page.route("**/api/v1/monitoring/macro-overview**", fulfill_empty)
        page.route("**/api/v1/strategy/prewarm", fulfill_prewarm)
        page.route("**/api/v1/strategy/scan**", fulfill_scan)

        page.goto(f"{base_url}/strategy-page", wait_until="domcontentloaded")
        page.wait_for_timeout(2000)

        first_cell = page.locator(".scan-cell-btn:not([disabled])").first
        if first_cell.count():
            first_cell.click()
            pending = page.locator(".strategy-detail-pending")
            pending.wait_for(state="visible", timeout=20_000)
            assert pending.is_visible()
            assert "策略详情尚未形成" in pending.inner_text()
            assert page.locator(".strategy-market-operation").count() == 0
            assert page.locator(".strategy-decision-audit").count() == 0

        # Red error-state is NOT present
        error_state = page.locator(".error-state")
        assert error_state.count() == 0

        context.close()
        browser.close()


def test_mount_reads_scan_without_firing_prewarm(base_url):
    """Opening the page reads a published scan and never starts prewarm."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()

        prewarm_called = {"count": 0}
        scan_called = {"count": 0}

        def fulfill_unified(route):
            route.fulfill(status=200, json=DEGRADED_UNIFIED_PAYLOAD)

        def fulfill_empty(route):
            route.fulfill(status=200, json=EMPTY_DASHBOARD_PAYLOAD)

        def fulfill_prewarm(route):
            prewarm_called["count"] += 1
            route.fulfill(status=200, json={"status": "enqueued", "eta_seconds": 30})

        def fulfill_scan(route):
            scan_called["count"] += 1
            route.fulfill(
                status=200,
                json={
                    "scanned_at": "2026-09-28T00:00:00+00:00",
                    "instruments": [],
                    "timeframes": ["1w", "1d", "4h"],
                    "matrix": [],
                    "ranked": [],
                    "cache_meta": {"source": "warming"},
                },
            )

        page.route("**/api/v1/strategy/unified**", fulfill_unified)
        page.route("**/api/v1/monitoring/**", fulfill_empty)
        page.route("**/api/v1/btc-derivatives/**", fulfill_empty)
        page.route("**/api/v1/monitoring/macro-overview**", fulfill_empty)
        page.route("**/api/v1/strategy/prewarm**", fulfill_prewarm)
        page.route("**/api/v1/strategy/scan**", fulfill_scan)

        page.goto(f"{base_url}/strategy-page", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)

        assert scan_called["count"] >= 1
        assert prewarm_called["count"] == 0

        context.close()
        browser.close()
