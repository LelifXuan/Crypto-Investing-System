"""The visible next node cannot be an expired cached event."""

import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def test_past_cached_node_never_appears_as_next_but_today_stays(base_url):
    items = [
        {
            "node_id": f"hype-{day}",
            "instrument_id": "hype-usdt-perp",
            "asset": "HYPE",
            "node_type": "scheduled_unlock",
            "event_at": f"2026-11-{day}T00:00:00Z",
            "event_time_precision": "day",
            "unlock_quantity": "9920000",
            "mark_price": "25",
            "market_value": "248000000",
            "price_as_of": "2026-10-01T00:00:00Z",
            "source": "fixture",
        }
        for day in ("06", "07", "08")
    ]
    for asset, hour in (("PAST", "11"), ("FUTURE", "13")):
        items.append(
            {
                "node_id": asset,
                "instrument_id": f"{asset.lower()}-usdt-perp",
                "asset": asset,
                "node_type": "scheduled_unlock",
                "event_at": f"2026-11-07T{hour}:00:00Z",
                "event_time_precision": "timestamp",
                "unlock_quantity": "10",
                "mark_price": "50",
                "market_value": "500",
                "source": "fixture",
            }
        )
    items.append(
        {
            "node_id": "last",
            "instrument_id": "last-usdt-perp",
            "asset": "LAST",
            "node_type": "scheduled_unlock",
            "event_at": "2026-11-08T23:30:00Z",
            "event_time_precision": "timestamp",
            "source": "fixture",
        }
    )
    items.sort(key=lambda item: item["event_at"])
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(
            viewport={"width": 2560, "height": 1440}, timezone_id="America/Los_Angeles"
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda message: errors.append(message.text) if message.type == "error" else None,
        )
        page.clock.set_fixed_time("2026-11-07T12:00:00Z")
        page.route(
            "**/market-events/supply-event-calendar*",
            lambda route: route.fulfill(json={"items": items, "coverage": []}),
        )
        page.goto(base_url + "/market-events-page", wait_until="domcontentloaded")
        page.locator(".supply-calendar-toggle").click()
        cards = page.locator(".supply-calendar-node")
        expect(cards).to_have_count(4)
        expect(cards.first).to_contain_text("11/07")
        expect(cards.first).to_contain_text("NEXT NODE")
        expect(cards.first).to_contain_text("价格截至 2026/10/01 08:00")
        expect(cards.filter(has_text="FUTURE")).to_contain_text("价格时间未知")
        expect(cards.filter(has_text="PAST")).to_have_count(0)
        expect(cards.last).to_contain_text("11/08")
        expect(page.locator(".supply-calendar-summary")).to_contain_text("2026/11/08")
        if output := os.getenv("WORKBENCH_SCREENSHOT_DIR"):
            destination = Path(output)
            destination.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(destination / "supply-upcoming-priced.png"), full_page=True)
        assert not errors
        browser.close()
