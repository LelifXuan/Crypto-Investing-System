"""cross_page_check 渲染契约（FIX-2 / P1-2，2026-11-16，跨页闭环）。

渲染入口已迁入生产挂载页 `pages/monitoringHome.js`（此前只在未挂载的
`pages/monitoring.js`）。本文件钉住三件事：

1. 四态注记：conflict / timeframe_divergence / unconfirmed / stale_sources
   各自携带独立状态（``data-check-status``）与消息显性渲染；aligned 无新
   信息不渲染注记；unavailable 冷启动缺态由读取状态行表达。
2. headline 防污染：headline 只承载 canonical 结论短句（后端以统一策略为
   为准生成），cross_page_check / main_conflict 的冲突措辞绝不并入结论行，
   核验注记与 headline 严格分行。
3. terminal_summary_external 数据通路：adapter.js 的
   ``terminalSummaryFromDashboard`` 是 strategy 模型与监控总览摘要共用的
   唯一抽取口，monitoringHome.js 消费同一通路。

浏览器四态断言用构造 payload（明确标识），构造输入只验证系统对输入的
处理，不代表真实市场出现过该情形。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
HOME = (ROOT / "app" / "static" / "pages" / "monitoringHome.js").read_text(encoding="utf-8")
MONITORING = (ROOT / "app" / "static" / "pages" / "monitoring.js").read_text(encoding="utf-8")
ADAPTER = (ROOT / "app" / "static" / "pages" / "strategy" / "adapter.js").read_text(
    encoding="utf-8"
)

FOUR_STATES = ["conflict", "timeframe_divergence", "unconfirmed", "stale_sources"]
CANONICAL_HEADLINE = "BTC 日线判断偏多。"
MESSAGES = {
    "conflict": (
        "btc-usdt-perp 1d 监控技术面偏多，同周期统一策略却为做空；"
        "两页方向冲突，暂停全局方向性结论。"
    ),
    "timeframe_divergence": (
        "btc-usdt-perp 日线与 4H 策略方向分歧；日线趋势不能直接充当短周期交易许可。"
    ),
    "unconfirmed": "同周期统一策略已完成判断，当前没有明确交易方向。",
    "stale_sources": "监控与统一策略快照不同步，暂不作跨页方向结论。",
}


# ---------- 静态渲染契约 ----------


def _function_block(source: str, marker: str, end_marker: str = "\nfunction ") -> str:
    start = source.find(marker)
    assert start >= 0, f"missing {marker!r}"
    end = source.find(end_marker, start + len(marker))
    return source[start:] if end < 0 else source[start:end]


def test_four_state_note_contract_in_production_renderer() -> None:
    assert (
        'CROSS_PAGE_NOTE_STATES = ["conflict", "timeframe_divergence", '
        '"unconfirmed", "stale_sources"]' in HOME
    )
    block = _function_block(HOME, "export function crossPageCheckNote", "\nexport function ")
    for state in FOUR_STATES:
        assert f'"{state}"' in HOME, state
    assert "CROSS_PAGE_NOTE_STATES.includes(status)" in block
    assert 'data-check-status="${e(status)}"' in block
    # aligned / unavailable 不进注记态表：aligned 无新信息，unavailable 是
    # 冷启动缺态，由读取状态行表达，两者都不得渲染成核验注记。
    assert '"aligned"' not in block
    assert '"unavailable"' not in block


def test_headline_is_never_polluted_by_cross_page_check() -> None:
    headline_block = _function_block(
        HOME, "export function canonicalSummaryHeadline", "\nfunction "
    )
    for banned in ("cross_page_check", "main_conflict", "message", "check"):
        assert banned not in headline_block, f"headline 构造引用了 {banned}"
    note_block = _function_block(HOME, "export function crossPageCheckNote", "\nexport function ")
    assert "headline" not in note_block, "注记构造不得回写 headline"
    # summary 模板里 headline 槽位只允许 canonicalSummaryHeadline() 的输出。
    assert 'class="terminal-summary-headline">${e(canonicalSummaryHeadline(summary))}' in HOME
    assert 'class="terminal-summary-cross-check" data-check-status=' in HOME


def test_home_summary_reads_monitoring_dashboard_for_check() -> None:
    assert "getMonitoringDashboard(SUMMARY_INSTRUMENT_ID" in HOME
    assert 'SUMMARY_INSTRUMENT_ID = "btc-usdt-perp"' in HOME
    assert 'SUMMARY_TIMEFRAME = "1d"' in HOME
    assert "terminalSummaryFromDashboard" in HOME


def test_terminal_summary_external_path_shared_with_home_renderer() -> None:
    assert "export function terminalSummaryFromDashboard" in ADAPTER
    assert "model.terminal_summary_external = terminalSummary" in ADAPTER
    assert 'from "./strategy/adapter.js"' in HOME


def test_monitoring_js_capability_migrated_but_file_kept() -> None:
    """monitoring.js 只迁能力不删文件：核验注记渲染迁出，其余保留。"""
    assert "export async function renderMonitoring" in MONITORING
    assert "monitoringHome.js" in MONITORING, "迁移注释应指向新渲染入口"
    block = _function_block(MONITORING, "function renderTerminalSummary", "\nfunction ")
    assert "terminal-summary-cross-check" not in block, "核验注记能力应已迁出 monitoring.js"
    # 未迁移的部分（headline 层级 / 周期徽标 / 等待态引导）保持不变。
    assert "terminal-summary-headline" in block
    assert "terminal-summary-timeframe" in block
    assert "terminal-summary-guidance" in block


def test_home_summary_keeps_legacy_verdict_card_classes_off() -> None:
    """监控总览不恢复旧合成裁决卡（.terminal-summary-card/.terminal-summary-vote）。"""
    for banned in (
        "terminal-summary-card",
        "terminal-summary-vote",
        'id="monitoring-terminal-summary"',
    ):
        assert banned not in HOME, banned
    assert 'id="macro-home-summary"' in HOME
    assert "全局市场摘要" in HOME


# ---------- 浏览器四态契约（构造 payload，明确标识） ----------


def _dashboard_payload(status: str, message: str) -> dict:
    return {
        "instrument_id": "btc-usdt-perp",
        "timeframe": "1d",
        "status": "ready",
        "cache_state": "fresh",
        "freshness_state": "fresh",
        "source_age_seconds": 3,
        "refresh_enqueued": False,
        "refresh_task_key": None,
        "snapshot_at": "2026-11-16T02:00:00+00:00",
        "macro_overview": None,
        "technical_observations": [],
        "alert_events": [],
        "cross_asset": [],
        "source_status": {},
        "terminal_summary": {
            "regime": "日线偏多",
            "bias": "偏多",
            "confidence": 72,
            "headline": CANONICAL_HEADLINE,
            "module_scores": {},
            "range_state": "NONE",
            "canonical_timeframe": "1d",
            "canonical_timeframe_label": "日线",
            "strategy_implication": "统一策略的交易许可以详情页为准。",
            "pending_strategy": False,
            "trade_decision": {"side": "SHORT", "permission": "conditional"},
            "main_conflict": message if status in {"conflict", "timeframe_divergence"} else None,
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


def _install_home_routes(page, payload: dict) -> None:
    def route_api(route):
        url = route.request.url
        if "/monitoring/dashboard" in url:
            route.fulfill(status=200, json=payload)
        elif "/monitoring/macro-overview" in url:
            route.fulfill(status=200, json={})
        elif "/research/market-overview" in url:
            route.fulfill(
                status=200,
                json={"generated_at": "2026-11-16T02:00:00+00:00", "observations": []},
            )
        elif "/precompute/" in url:
            route.fulfill(status=200, json={"status": "disabled", "queued_keys": [], "tasks": []})
        else:
            route.fulfill(status=200, json={})

    page.route("**/api/v1/**", route_api)


@pytest.mark.parametrize("status", FOUR_STATES)
def test_production_home_renders_four_state_cross_check_note(base_url, status):
    message = MESSAGES[status]
    payload = _dashboard_payload(status, message)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_home_routes(page, payload)
        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")

        summary = page.locator("#macro-home-summary")
        note = summary.locator(f".terminal-summary-cross-check[data-check-status='{status}']")
        expect(note).to_have_count(1)
        expect(note).to_contain_text(message)
        headline = summary.locator(".terminal-summary-headline")
        # headline 防污染：结论行只含 canonical 短句，核验消息严格分行。
        expect(headline).to_have_text(CANONICAL_HEADLINE)
        expect(
            summary.locator(".terminal-summary-headline .terminal-summary-cross-check")
        ).to_have_count(0)
        # 周期徽标仍随 canonical 结论下发（UI3-JOUR-001）。
        expect(summary.locator(".terminal-summary-timeframe")).to_contain_text("日线投影")
        assert not errors, errors
        context.close()
        browser.close()


def test_aligned_state_renders_no_note_and_keeps_headline(base_url):
    payload = _dashboard_payload(
        "aligned", "监控技术面与统一策略同周期方向一致；交易权限仍以统一策略为准。"
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_home_routes(page, payload)
        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")

        summary = page.locator("#macro-home-summary")
        expect(summary.locator(".terminal-summary-headline")).to_have_text(CANONICAL_HEADLINE)
        expect(summary.locator(".terminal-summary-cross-check")).to_have_count(0)
        assert not errors, errors
        context.close()
        browser.close()


def test_missing_summary_shows_availability_not_a_verdict(base_url):
    payload = _dashboard_payload(
        "unavailable", "监控与统一策略的同周期快照尚未齐备，跨页方向待核验。"
    )
    payload["terminal_summary"] = None
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1440})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        _install_home_routes(page, payload)
        page.goto(f"{base_url}/monitoring-page", wait_until="domcontentloaded")

        summary = page.locator("#macro-home-summary")
        expect(summary.locator(".macro-home-summary-status")).to_be_visible()
        expect(summary.locator(".terminal-summary-cross-check")).to_have_count(0)
        expect(summary.locator(".terminal-summary-headline")).to_have_count(0)
        assert not errors, errors
        context.close()
        browser.close()
