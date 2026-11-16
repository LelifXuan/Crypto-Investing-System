"""REST-to-ESM proof of the pending pure kernel, not a new displayed UI feature."""

from datetime import datetime, timedelta, timezone

import pytest
from playwright.async_api import async_playwright
from test_research_observations import episode
from test_research_publication import publisher as publisher
from test_research_temporal import counts, publish
from test_research_workbench_api import api as api
from test_workbench_browser_contract import BASE_URL

from app.services.research_temporal import condition_frame


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
async def test_canonical_rest_context_runs_in_browser_without_new_network_or_events(
    api, width, height
):
    client, service, _ = api
    publisher = service.publications
    analysis, bars = episode(((111, 114, 109),))
    close = datetime.fromtimestamp(analysis.event_time_ms // 1000, timezone.utc)
    four, history = await publish(publisher, close, bars=bars)
    day, daily_history = await publish(publisher, close.replace(hour=0), timeframe="1d")
    cutoff = close + timedelta(minutes=1)
    before = await counts(publisher)
    response = await client.get(
        "/api/v1/research/observations/BTC",
        params={
            "snapshot_id": four.snapshot_id,
            "product": "SPOT",
            "as_of": cutoff.isoformat(),
            "include_context": "true",
            "day_snapshot_id": day.snapshot_id,
        },
    )
    assert response.status_code == 200
    ctx = response.json()["condition_context"]
    frames = {
        key: condition_frame(
            snap, data, closed_by_ms=four.analysis.event_time_ms, basis="published_input"
        ).model_dump(mode="json")
        for key, snap, data in (("four_hour", four, history), ("daily", day, daily_history))
    }
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": width, "height": height})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            loaded = await page.goto(f"{BASE_URL}/health/ready", wait_until="domcontentloaded")
            assert loaded.status == 200
            result = await page.evaluate(
                """async ({previous,current,asOf})=>{
                  const {comparePriceConditions}=await import(
                    '/static/pages/research/condition_transitions.js');
                  const {compareDecimal}=await import('/static/pages/research/reasoning.js');
                  return comparePriceConditions(previous,current,compareDecimal,{asOf});
                }""",
                {
                    "previous": {
                        "four_hour": ctx["previous_four_hour"],
                        "daily": ctx["previous_daily"],
                    },
                    "current": frames,
                    "asOf": cutoff.isoformat(),
                },
            )
            assert result["status"] == "comparable"
            assert result["change"] == "advanced"
            assert result["structure"][0]["previous"] == "waiting_retest"
            assert result["structure"][0]["current"] == "retest_latest"
            assert result["current"]["groups"]["flow"]["state"] == "unknown"
            assert result["scope"] == "closed_price_conditions_only"
            assert not errors
        finally:
            await browser.close()
    assert await counts(publisher) == before
    assert not service.jobs._tasks
