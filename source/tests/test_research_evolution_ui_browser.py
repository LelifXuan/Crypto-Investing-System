"""Actual v24 page: publication read, fallback LKG, compact capture and replay.

Browser plugin is unavailable; these cases run real Chromium through Playwright.
"""

import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_divergence_evolution_capture import staged_request
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import BASE_URL

from app.schemas.research_price import ResearchPriceSnapshot
from app.services.research_chart import build_research_chart
from app.services.research_divergence import divergence_trace


@pytest.fixture
async def evolution_ui(publisher):
    request, _ = await staged_request(publisher)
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
    return request, charts, traces


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_v24_current_lkg_and_saved_compact_attachment_replay(evolution_ui, width, height, tmp_path):
    request, charts, traces = evolution_ui
    inputs = request.inputs
    state = {"evolution_calls": 0, "legacy_calls": 0}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport=dict(width=width, height=height))
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            install_research(page, state)
            install_capture(page, state)

            def route(call):
                parts = urlsplit(call.request.url)
                path, query = unquote(parts.path), parse_qs(parts.query)
                if path.endswith("/workbench"):
                    call.fulfill(json=inputs["data"])
                elif path.endswith("/observations/BTC"):
                    call.fulfill(json=inputs["observations"])
                elif path.endswith("/divergence-evolution/BTC"):
                    state["evolution_calls"] += 1
                    if state.get("fail"):
                        call.fulfill(status=503, json={"detail": "fixture: supplement unavailable"})
                    else:
                        call.fulfill(json=inputs["divergenceEvolution"])
                elif path.endswith("/divergence-context/BTC"):
                    state["legacy_calls"] += 1
                    call.fulfill(json=inputs["divergences"]["current"])
                elif path.endswith("/divergence-series/BTC"):
                    call.fulfill(json=traces[query["timeframe"][0]])
                elif "/snapshots/" in path and path.endswith("/chart"):
                    identity = path.split("/snapshots/", 1)[1].rsplit("/", 1)[0]
                    if identity in charts:
                        chart = {**charts[identity]}
                        chart["points"] = chart["points"][-int(query.get("limit", [120])[0]) :]
                        call.fulfill(json=chart)
                    else:
                        call.fallback()
                else:
                    call.fallback()

            page.route("**/api/v1/research/**", route)
            assert (
                page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded").status == 200
            )
            expected = request.output["divergenceEvolutionContext"]
            expect(page.locator(".research-context-main")).to_have_attribute(
                "data-reading-version", "research-reading-v27"
            )
            expect(page.locator("[data-weekly-contact-focus]")).to_have_text(expected["focus"])
            expect(page.locator("[data-divergence-change]")).to_contain_text(expected["notice"])
            assert state["evolution_calls"] == 1 and state["legacy_calls"] == 0
            page.get_by_role("button", name="展开判断依据", exact=True).click()
            expect(page.locator('[data-reason="divergence-evolution"]')).to_contain_text(
                expected["summary"]
            )
            directory = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", str(tmp_path))) / "evolution"
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(directory / f"current-{width}x{height}.png"), full_page=True)
            # A failed supplement uses a valid v1 base and retains the matching
            # old supplement as LKG. This is not a second market direction.
            state["fail"] = True
            page.evaluate(
                "async()=>{const m=await import('/static/core/api.js');"
                "m.invalidateCache('/research/divergence-evolution/');}"
            )
            page.get_by_role("button", name="日线", exact=True).click()
            page.get_by_role("button", name="4H", exact=True).click()
            expect(page.locator("[data-weekly-contact-focus]")).to_contain_text("上次证据")
            expect(page.locator("[data-divergence-focus]")).not_to_contain_text("上次证据")
            assert state["legacy_calls"] >= 1
            page.get_by_role("button", name="判断留档", exact=True).click()
            page.get_by_role("button", name="保存当前判断", exact=True).click()
            open_saved_reading(page)
            body = state["posts"][-1]
            attachment = body["inputs"]["divergenceEvolution"]
            assert attachment["schema_version"] == "research-divergence-evolution-attachment-v1"
            assert "current" not in attachment and body["inputs"]["divergenceEvolutionError"]
            expect(page.locator("[data-captured-weekly-contact]")).to_contain_text("上次证据")
            page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
            expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
            page.locator(".research-reading-capture details summary").click()
            page.screenshot(path=str(directory / f"saved-{width}x{height}.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
            assert not errors
        finally:
            browser.close()
