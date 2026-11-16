"""Browser plugin not available; Playwright checks synthetic bound archive cases.

Research -> matching price/indicator anchors -> mode/range/fold -> failure LKG,
scope switch and frozen replay. Actual HTTP capture is verified separately.
"""

import os
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from automatic_read_support import wake_reader
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_divergence_capture import divergent_request
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading
from test_research_temporal import CLOSE, publish
from test_workbench_browser_contract import BASE_URL

from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_chart import build_research_chart
from app.services.research_divergence import divergence_trace
from app.services.research_observations import ResearchObservationService
from app.services.research_technical import trend_systems


@pytest.fixture
async def divergence_ui(publisher):
    request, _ = await divergent_request(publisher)
    charts, traces = {}, {}
    for view in request.inputs["data"]["prices"]:
        snapshot = ResearchPriceSnapshot.model_validate(view["snapshot"])
        history = await publisher.history(snapshot)
        charts[snapshot.snapshot_id] = build_research_chart(snapshot, history, 120).model_dump(
            mode="json"
        )
        traces[view["series"]["timeframe"]] = divergence_trace(
            snapshot, history, limit=480
        ).model_dump(mode="json")
    revised = deepcopy(request.inputs)
    current = next(v for v in revised["data"]["prices"] if v["series"]["timeframe"] == "4h")
    original = ResearchPriceSnapshot.model_validate(current["snapshot"])
    history = await publisher.history(original)
    bars = (
        *history.candles[:-1],
        history.candles[-1].model_copy(
            update={k: Decimal(99) for k in ("open", "high", "low", "close")}
        ),
    )
    at = datetime.fromisoformat(
        request.inputs["data"]["generated_at"].replace("Z", "+00:00")
    ) + timedelta(seconds=5)
    snapshot, history = await publish(
        publisher, CLOSE, seen=at, bars=bars, parent=original.snapshot_id
    )
    current.update(
        snapshot=snapshot.model_dump(mode="json"),
        trend_systems=trend_systems(snapshot.analysis).model_dump(mode="json"),
    )
    revised["data"]["generated_at"] = at.isoformat()
    day = next(v for v in revised["data"]["prices"] if v["series"]["timeframe"] == "1d")[
        "snapshot"
    ]["snapshot_id"]
    revised["observations"] = (
        await ResearchObservationService(publisher, clock=lambda: at).read(
            asset="BTC",
            product="SPOT",
            snapshot_id=snapshot.snapshot_id,
            day_snapshot_id=day,
            as_of=at,
            include_horizons=True,
        )
    ).model_dump(mode="json")
    charts[snapshot.snapshot_id] = build_research_chart(snapshot, history, 120).model_dump(
        mode="json"
    )
    revised_traces = {
        **traces,
        "4h": divergence_trace(snapshot, history, limit=480).model_dump(mode="json"),
    }
    return dict(
        inputs=request.inputs,
        charts=charts,
        traces=traces,
        revised=revised,
        revised_traces=revised_traces,
        revised_id=snapshot.snapshot_id,
    )


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_bound_divergence_modes_lkg_scope_and_saved_replay(divergence_ui, width, height):
    state = {"calls": []}
    inputs = divergence_ui["inputs"]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=dict(width=width, height=height))
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_research(page, state)
        install_capture(page, state)

        def route(request):
            parts = urlsplit(request.request.url)
            path = unquote(parts.path)
            query = parse_qs(parts.query)
            selected = divergence_ui["revised"] if state.get("revision") else inputs
            if path.endswith("/refresh"):
                request.fulfill(json={"jobs": []})
                return
            if path.endswith("/workbench"):
                request.fulfill(json=selected["data"])
                return
            if path.endswith("/observations/BTC"):
                request.fulfill(json=selected["observations"])
                return
            if path.endswith("/divergence-context/BTC"):
                state["calls"].append("context")
                request.fulfill(status=503, json={"detail": "fixture_unavailable"}) if state.get(
                    "fail"
                ) else request.fulfill(json=inputs["divergences"]["current"])
                return
            if path.endswith("/divergence-series/BTC"):
                state["calls"].append("trace")
                traces = (
                    divergence_ui["revised_traces"]
                    if state.get("revision")
                    else divergence_ui["traces"]
                )
                request.fulfill(json=traces[query["timeframe"][0]])
                return
            if "/snapshots/" in path and path.endswith("/chart"):
                identity = path.split("/snapshots/", 1)[1].rsplit("/", 1)[0]
                if identity in divergence_ui["charts"]:
                    chart = dict(divergence_ui["charts"][identity])
                    chart["points"] = chart["points"][-int(query.get("limit", [120])[0]) :]
                    request.fulfill(json=chart)
                    return
            request.fallback()

        page.route("**/api/v1/research/**", route)
        assert page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded").status == 200
        expect(page.locator("[data-divergence-focus]")).to_contain_text("DIF底背离")
        page.wait_for_function(
            "document.querySelector('#research-divergence-chart')?.dataset.eventId"
        )
        event = page.locator("#research-divergence-chart").get_attribute("data-event-id")
        assert (
            page.locator("#research-candle-chart").get_attribute("data-divergence-event") == event
        )
        calls = len(state["calls"])
        page.get_by_role("button", name="RSI", exact=True).click()
        page.wait_for_function(
            "document.querySelector('#research-divergence-chart')?.dataset.eventId"
        )
        assert len(state["calls"]) == calls
        page.get_by_role("button", name="MACD", exact=True).click()
        page.get_by_role("button", name="60 根", exact=True).click()
        page.wait_for_function(
            "document.querySelector('#research-divergence-chart')?.dataset.traceCount==='60'"
        )
        page.get_by_role("button", name="收起副图", exact=True).click()
        expect(page.locator("#research-divergence-chart")).to_have_count(0)
        page.get_by_role("button", name="展开副图", exact=True).click()
        page.wait_for_function(
            "document.querySelector('#research-divergence-chart')?.dataset.eventId"
        )
        state["fail"] = True
        page.evaluate(
            "async()=>{const m=await import('/static/core/api.js');"
            "m.invalidateCache('/research/divergence-context/');}"
        )
        page.get_by_role("button", name="日线", exact=True).click()
        page.get_by_role("button", name="4H", exact=True).click()
        expect(page.locator("[data-divergence-focus]")).to_contain_text("上次证据")
        state["fail"] = False
        page.get_by_role("button", name="日线", exact=True).click()
        page.get_by_role("button", name="4H", exact=True).click()
        expect(page.locator("[data-divergence-focus]")).not_to_contain_text("上次证据")
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        expect(page.locator('[data-reason="divergence"]')).to_contain_text("首次价格验证")
        target = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", "tests/screenshots"))
        target.mkdir(parents=True, exist_ok=True)
        page.evaluate("scrollTo(0,0);document.activeElement?.blur()")
        page.screenshot(
            path=str(target / f"divergence-current-{width}x{height}.png"), full_page=True
        )
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator("[data-captured-divergence]")).to_contain_text("DIF底背离")
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        page.locator(".research-reading-capture details summary").click()
        page.evaluate("scrollTo(0,0);document.activeElement?.blur()")
        page.screenshot(path=str(target / f"divergence-saved-{width}x{height}.png"), full_page=True)
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        state.update(revision=True, fail=True)
        wake_reader(page)
        expect(page.locator("#research-candle-chart")).to_have_attribute(
            "data-snapshot-id", divergence_ui["revised_id"]
        )
        expect(page.locator("[data-divergence-focus]")).to_have_count(0)
        expect(page.locator("#research-divergence-chart")).to_have_count(0)
        page.get_by_role("button", name="判断留档", exact=True).click()
        with page.expect_request(
            lambda req: req.method == "POST" and req.url.endswith("/research/readings")
        ) as captured:
            page.get_by_role("button", name="保存当前判断", exact=True).click()
        assert captured.value.post_data_json["inputs"]["divergences"] == {"current": None}
        assert (
            captured.value.post_data_json["output"]["divergenceContext"]["fourHour"]["status"]
            == "unknown"
        )
        assert not errors
        browser.close()
