"""黄金市场方向卡与加仓确认清单的浏览器契约（2026-10-11，黄金指引批）。

后端 market_direction（三驱动投票合成）与 dip_add.confirmation_checks
（当前值 vs 阈值）通过 /gold/workbench 下发。本测试用 route 拦截注入
两态 payload，验证前端渲染契约：
- LONG 态：方向卡 data-direction="LONG"、verdict 偏多、三驱动行、
  确认清单显示通过计数与差距行；
- 无数据态：verdict 渲染"数据积累中"，禁止编造方向。
"""

from __future__ import annotations

import json

from playwright.sync_api import sync_playwright


def _check(key, label, current, threshold, comparison, passed, display, threshold_display):
    return {
        "key": key,
        "label": label,
        "current": current,
        "threshold": threshold,
        "comparison": comparison,
        "passed": passed,
        "display": display,
        "threshold_display": threshold_display,
    }


def _workbench_payload(*, direction: dict, dip_add: dict, base_dca: dict | None = None) -> dict:
    return {
        "schema_version": "2.0.0",
        "snapshot": {"status": "ok", "observed_at": "2026-10-11T02:00:00+00:00"},
        "portfolio": {
            "policy_id": "p1",
            "policy_version": 1,
            "base_currency": "USD",
        },
        "strategic_allocation": {
            "allocation_state": "STRATEGIC_UNDERWEIGHT",
            "current_weight": "0.05",
            "target_min": "0.05",
            "target_max": "0.15",
            "gap_amount": "5000",
            "no_sell_default": True,
        },
        "base_dca": base_dca
        or {
            "status": "EXECUTE",
            "amount": "500",
            "reason_codes": ["BASE_DCA_DUE"],
            "action_now": "执行今日基础定投 500 USD。",
        },
        "dip_add": dip_add,
        "market_scenarios": {"active_scenarios": [], "active_scenario": None},
        "market_direction": direction,
        "technical_summary": {
            "price": 2100.0,
            "ma50": 2050.0,
            "sma200": 1980.0,
            "rsi14": 62.0,
            "bollinger_pctb": 0.55,
            "drawdown_60d": "-0.04",
        },
        "derivatives": {"oi_change_4w": 0.05, "funding_rate": 0.0001},
        "chart_series_or_chart_token": {
            "snapshot_id": "gfixture",
            "path": "/api/v1/gold/workbench/charts/gfixture",
            "count": 0,
        },
        "source_manifest": [
            {"source_key": key, "ready": True, "freshness_state": state, "age_seconds": None}
            for key, state in [
                ("gold_policy", "fresh"),
                ("gold_spot_quote", "fresh"),
                ("gold_derivatives", "degraded"),
                ("gold_observed_at", "fresh"),
            ]
        ],
        "refresh_state": "ok",
    }


_BULL_TREND_DETAIL = "价格站上 MA50，且 MA50 高于 MA200（多头排列）"
_BULL_DERIV_DETAIL = "4 周持仓上升且资金费率为正（多头资金流入）"

LONG_PAYLOAD = _workbench_payload(
    direction={
        "direction": "LONG",
        "label": "偏多",
        "confidence": "high",
        "score": 3,
        "reason_codes": ["TREND_BULLISH_MA_STACK", "MOMENTUM_BULLISH", "DERIVATIVES_BULLISH"],
        "drivers": [
            {"name": "趋势", "vote": "bull", "detail": _BULL_TREND_DETAIL},
            {"name": "动量", "vote": "bull", "detail": "RSI14 62 偏强且价格高于 EMA20"},
            {"name": "衍生品", "vote": "bull", "detail": _BULL_DERIV_DETAIL},
        ],
        "notes": [],
        "missing": [],
    },
    dip_add={
        "status": "WAIT_DRAWDOWN",
        "mode": "fixed_amount",
        "amount": "0",
        "reason_codes": ["DRAWDOWN_NOT_REACHED"],
        "confirmations": {"passed": 1, "required": 3},
        "drawdown_60d": "-0.042",
        "drawdown_threshold": "0.08",
        "cooldown_until": None,
        "action_now": "不执行黄金坑加仓；基础定投按独立状态处理。",
        "confirmation_checks": [
            _check("rsi_14", "RSI14 超卖", 62.0, 40.0, "lte", False, "62.0", "≤ 40"),
            _check("boll_pct_b", "布林 %B 贴近下轨", 0.55, 0.2, "lte", False, "0.55", "≤ 0.20"),
            _check(
                "ema20_distance", "EMA20 偏离 ≤ −2%", 0.012, -0.02, "lte", False, "1.20%", "≤ -2%"
            ),
            _check("cci_20", "CCI20 ≤ −80", None, -80.0, "lte", False, "数据积累中", "≤ -80"),
            _check("volume_zscore", "量能 Z ≥ 1.5（放量）", 1.8, 1.5, "gte", True, "1.80", "≥ 1.5"),
        ],
    },
)

NO_DATA_PAYLOAD = _workbench_payload(
    direction={
        "direction": None,
        "label": None,
        "confidence": None,
        "score": 0,
        "reason_codes": [],
        "drivers": [
            {"name": "趋势", "vote": "missing", "detail": "均线或最新价未就绪"},
            {"name": "动量", "vote": "missing", "detail": "动量指标未就绪"},
            {"name": "衍生品", "vote": "missing", "detail": "衍生品快照未就绪"},
        ],
        "notes": ["关键输入未就绪，方向判断暂不可用"],
        "missing": ["MA50/最新价", "RSI/EMA20 偏离", "衍生品持仓/资金费率"],
    },
    dip_add={
        "status": "NO_POLICY",
        "mode": "fixed_amount",
        "amount": "0",
        "reason_codes": [],
        "confirmations": {"passed": 0, "required": 3},
        "drawdown_60d": None,
        "drawdown_threshold": None,
        "cooldown_until": None,
        "action_now": "不执行黄金坑加仓；基础定投按独立状态处理。",
        "confirmation_checks": [],
    },
    base_dca={"status": "NO_POLICY"},
)


def _route_gold(page, payload: dict) -> None:
    def fulfill_workbench(route):
        route.fulfill(status=200, json=payload)

    page.route("**/api/v1/gold/workbench", fulfill_workbench)
    page.route("**/api/v1/gold/derivatives**", lambda r: r.fulfill(status=200, json={}))
    page.route(
        "**/api/v1/gold/workbench/charts/**", lambda r: r.fulfill(status=200, json={"candles": []})
    )
    page.route("**/api/v1/precompute/**", lambda r: r.fulfill(status=200, json={"tasks": []}))


def test_long_direction_renders_verdict_drivers_and_checklist(base_url):
    payload_dump = json.dumps(LONG_PAYLOAD, ensure_ascii=False)
    assert "偏多" in payload_dump  # fixture sanity：方向标签确实在 payload 里
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1600})
        page = context.new_page()
        _route_gold(page, LONG_PAYLOAD)

        page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
        card = page.locator(".gold-direction-card[data-direction='LONG']")
        card.wait_for(timeout=15_000)
        assert "偏多" in card.inner_text()
        assert "置信度" in card.inner_text() and "净票 +3/3" in card.inner_text()
        drivers = page.locator(".gold-direction-driver")
        assert drivers.count() == 3, "趋势/动量/衍生品三驱动必须各占一行"
        checklist = page.locator(".gold-dip-checklist")
        assert checklist.count() == 1
        assert "1/5 通过" in checklist.inner_text()
        assert checklist.locator(".gold-dip-check.is-passed").count() == 1
        assert "还差" in checklist.locator(".gold-dip-distance").inner_text()
        context.close()
        browser.close()


def test_no_data_direction_renders_honest_insufficient_state(base_url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 2560, "height": 1600})
        page = context.new_page()
        _route_gold(page, NO_DATA_PAYLOAD)

        page.goto(f"{base_url}/gold-allocation-page", wait_until="domcontentloaded")
        card = page.locator(".gold-direction-card[data-direction='none']")
        card.wait_for(timeout=15_000)
        text = card.inner_text()
        assert "数据积累中" in text, "无数据必须如实降级，不得渲染方向"
        assert "偏多" not in text and "偏空" not in text
        assert "MA50/最新价" in text, "缺失输入必须披露"
        # NO_POLICY 的 TODAY 行要指向策略表单而不是死胡同。
        assert "表单保存后" in page.locator(".gold-spot-dca").inner_text()
        context.close()
        browser.close()
