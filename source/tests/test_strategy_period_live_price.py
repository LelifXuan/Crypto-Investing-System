"""A fresh quote must invalidate each independent period plan it crosses."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect, sync_playwright
from test_strategy_drawer_loading_browser import BASE_URL, _scan
from test_strategy_fifteen_drawers_browser import _payload

from app.services.market import MarketService
from app.services.strategy_unified.price_guard import _guard_cached_strategy
from app.services.strategy_unified.trade_decision import reconcile_cached_strategy


def _period(side, stop, status="READY"):
    return {
        "side": side,
        "status": status,
        "permission": "allow" if status == "READY" else "conditional",
        "position_cap": "standard",
        "invalidation_price": stop,
        "entry_zone": ["100", "101"],
        "take_profit_1": "105",
        "horizon_target": "110",
        "risk_reward": {"value": "2", "passed": True},
        "first_risk_reward": "1",
        "expected_move_pct": "10",
        "stop_distance_pct": "2",
        "order_type": "CONDITIONAL_LIMIT",
        "order_status": status,
        "levels_active": True,
        "recommended_leverage": 2,
        "planned_leverage": 2,
        "max_leverage": 3,
    }


@pytest.mark.parametrize(
    ("side", "price", "stop"),
    [
        ("LONG", "100.000000000000000001", "100.000000000000000002"),
        ("SHORT", "100.000000000000000002", "100.000000000000000001"),
    ],
)
def test_live_quote_blocks_only_crossed_periods_without_mutating_snapshot(side, price, stop):
    other_side = "SHORT" if side == "LONG" else "LONG"
    untouched_stop = "200" if other_side == "SHORT" else "50"
    original = {
        "unified_state": {},
        "trade_decision": {"side": "NONE"},
        "opportunity_decisions": {
            "1d": _period(side, stop),
            "4h": _period(side, stop, "WAIT_TRIGGER"),
            "1w": _period(other_side, untouched_stop),
        },
    }
    before = deepcopy(original)
    guarded, invalidated = reconcile_cached_strategy(
        original,
        latest_price=Decimal(price),
        price_as_of=datetime.now(UTC).isoformat(),
        price_source="test",
    )
    assert invalidated
    assert original == before
    for timeframe in ("1d", "4h"):
        decision = guarded["opportunity_decisions"][timeframe]
        assert decision["status"] == "SETUP_INVALIDATED"
        assert decision["permission"] == "observe"
        assert decision["order_type"] == "NONE"
        assert decision["levels_active"] is False
        assert decision["entry_zone"] == []
        assert decision["recommended_leverage"] == decision["planned_leverage"] == 0
    assert guarded["opportunity_decisions"]["1w"] == before["opportunity_decisions"]["1w"]


@pytest.mark.asyncio
async def test_live_quote_reports_its_actual_expiry(monkeypatch):
    quote_time = datetime.now(UTC) - timedelta(seconds=10)

    async def get_best_mark(self, instrument_id, prefer_live=True, *, persist_live=True):
        assert persist_live is False
        return SimpleNamespace(mark_price=Decimal("100"), ts_event=quote_time, source="test")

    monkeypatch.setattr(MarketService, "get_best_mark", get_best_mark)
    guarded, _ = await _guard_cached_strategy(
        object(), "btc-usdt-perp", {"trade_decision": {"side": "NONE"}}
    )
    assert guarded["price_freshness"] == "fresh"
    assert datetime.fromisoformat(guarded["price_valid_until"]) == quote_time + timedelta(
        seconds=60
    )


def test_drawer_does_not_offer_a_period_plan_after_live_price_crosses_stop(tmp_path):
    published = _payload("btc")
    opportunity = published["opportunity_decisions"]["4h"]
    assert opportunity["status"] == "READY"
    live_price = Decimal(opportunity["invalidation_price"])
    guarded, _ = reconcile_cached_strategy(
        published,
        latest_price=live_price,
        price_as_of=datetime.now(UTC).isoformat(),
        price_source="test",
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route_api(route):
                url = route.request.url
                route.fulfill(
                    json=_scan(published)
                    if "/strategy/scan" in url
                    else guarded
                    if "/strategy/unified" in url
                    else {}
                )

            page.route("**/api/v1/**", route_api)
            page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
            page.locator(
                '.scan-cell-btn[data-instrument="btc-usdt-perp"][data-timeframe="4h"]'
            ).click()
            panel = page.locator(".strategy-period-opportunity")
            expect(panel).to_be_visible()
            expect(panel.locator(".strategy-period-gate")).to_have_attribute(
                "data-trade-eligible", "false"
            )
            expect(panel).to_contain_text("失效")
            assert panel.locator(".strategy-plan-prices").count() == 0
            page.screenshot(path=str(tmp_path / "period-invalidated.png"), full_page=True)
            assert not errors
        finally:
            browser.close()


def test_reopening_drawer_rechecks_the_live_quote_without_changing_snapshot():
    published = _payload("btc")
    opportunity = published["opportunity_decisions"]["4h"]
    guarded, _ = reconcile_cached_strategy(
        published,
        latest_price=Decimal(opportunity["invalidation_price"]),
        price_as_of=datetime.now(UTC).isoformat(),
        price_source="test",
    )
    reads = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route_api(route):
                if "/strategy/scan" in route.request.url:
                    route.fulfill(json=_scan(published))
                elif "/strategy/unified" in route.request.url:
                    reads.append(route.request.url)
                    route.fulfill(json=published if len(reads) == 1 else guarded)
                else:
                    route.fulfill(json={})

            page.route("**/api/v1/**", route_api)
            page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
            cell = page.locator(
                '.scan-cell-btn[data-instrument="btc-usdt-perp"][data-timeframe="4h"]'
            )
            cell.click()
            gate = page.locator(".strategy-period-gate")
            expect(gate).to_have_attribute("data-trade-eligible", "true")
            page.locator("#strategy-detail-close").click()
            expect(page.locator("#strategy-detail-panel")).to_have_count(0)
            cell.click()
            expect(gate).to_have_attribute("data-trade-eligible", "false")
            assert len(reads) == 2
            assert all("force=false" in url for url in reads)
            assert not errors
        finally:
            browser.close()


def test_open_drawer_renders_changed_live_guard_with_same_snapshot():
    published = _payload("btc")
    opportunity = published["opportunity_decisions"]["4h"]
    guarded, _ = reconcile_cached_strategy(
        published,
        latest_price=Decimal(opportunity["invalidation_price"]),
        price_as_of=datetime.now(UTC).isoformat(),
        price_source="test",
    )
    reads = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})

            def route_api(route):
                if "/strategy/scan" in route.request.url:
                    route.fulfill(json=_scan(published))
                elif "/strategy/unified" in route.request.url:
                    reads.append(route.request.url)
                    route.fulfill(json=published if len(reads) == 1 else guarded)
                else:
                    route.fulfill(json={})

            page.route("**/api/v1/**", route_api)
            page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
            page.locator(
                '.scan-cell-btn[data-instrument="btc-usdt-perp"][data-timeframe="4h"]'
            ).click()
            gate = page.locator(".strategy-period-gate")
            expect(gate).to_have_attribute("data-trade-eligible", "true")
            # Reconnect wakes the existing automatic reader immediately.
            page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(gate).to_have_attribute("data-trade-eligible", "false")
            assert len(reads) >= 2
        finally:
            browser.close()


@pytest.mark.parametrize("failure", ["refresh_error", "quote_expired"])
def test_drawer_withdraws_plan_when_live_quote_can_no_longer_be_verified(failure):
    published = _payload("btc")
    now = datetime.now(UTC)
    published.update(
        price_as_of=now.isoformat(),
        price_freshness="fresh",
        price_valid_until=(
            now + timedelta(seconds=2 if failure == "quote_expired" else 60)
        ).isoformat(),
    )
    reads = []
    state = {"recovered": False}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})

            def route_api(route):
                if "/strategy/scan" in route.request.url:
                    route.fulfill(json=_scan(published))
                elif "/strategy/unified" in route.request.url:
                    reads.append(route.request.url)
                    if len(reads) == 1 or state["recovered"]:
                        if failure == "quote_expired" and len(reads) == 1:
                            published["price_valid_until"] = (
                                datetime.now(UTC) + timedelta(seconds=2)
                            ).isoformat()
                        route.fulfill(json=published)
                    else:
                        route.fulfill(status=503, json={"detail": "quote unavailable"})
                else:
                    route.fulfill(json={})

            page.route("**/api/v1/**", route_api)
            page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
            page.locator(
                '.scan-cell-btn[data-instrument="btc-usdt-perp"][data-timeframe="4h"]'
            ).click()
            gate = page.locator(".strategy-period-gate")
            expect(gate).to_have_attribute("data-trade-eligible", "true")
            if failure == "refresh_error":
                page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(gate).to_have_attribute("data-trade-eligible", "false", timeout=10_000)
            expect(gate).to_contain_text("暂停执行")
            assert page.locator(".strategy-plan-prices").count() == 0
            if failure == "refresh_error":
                state["recovered"] = True
                page.evaluate("window.dispatchEvent(new Event('online'))")
                expect(gate).to_have_attribute("data-trade-eligible", "true", timeout=10_000)
        finally:
            browser.close()


def test_scan_and_drawer_preserve_distinct_fractional_plan_prices():
    published = _payload("btc")
    period = published["opportunity_decisions"]["4h"]
    period.update(
        side="SHORT",
        trigger_direction="SHORT",
        entry_zone=["0.000095", "0.0001"],
        invalidation_price="0.00011",
        take_profit_1="0.00008",
        horizon_target="0.00006",
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})

            def route_api(route):
                url = route.request.url
                route.fulfill(
                    json=_scan(published)
                    if "/strategy/scan" in url
                    else published
                    if "/strategy/unified" in url
                    else {}
                )

            page.route("**/api/v1/**", route_api)
            page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
            page.get_by_role("button", name="机会列表").click()
            card = page.locator(
                '.scan-ranked-card[data-instrument="btc-usdt-perp"][data-timeframe="4h"]'
            )
            expect(card).to_contain_text("0.000095 – 0.0001")
            expect(card).to_contain_text("止损 0.00011")
            expect(page.locator("#strategy-scan-ranked")).to_contain_text("点击机会核验最新价格")
            card.click()
            panel = page.locator(".strategy-period-opportunity")
            expect(panel.locator('[data-plan-metric="entry"] dd')).to_have_text("0.000095 – 0.0001")
            expect(panel.locator('[data-plan-metric="stop"] dd')).to_have_text("0.00011")
        finally:
            browser.close()
