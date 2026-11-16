"""Browser plugin unavailable; structured current/archive policy with real source validation."""

import os
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research, open_research_evidence
from test_research_fomc import KNOWN
from test_research_fomc import registered as registered
from test_research_fomc_capture import candidate
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading, worker_tracker
from test_workbench_browser_contract import BASE_URL

from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_chart import build_research_chart
from app.services.research_readings import ReadingService


@pytest.fixture
async def fomc_ui(publisher, registered):
    state = await candidate(publisher, registered)
    charts = {}
    for view in state["data"]["prices"]:
        snapshot = await publisher.snapshot(view["snapshot"]["snapshot_id"], as_of=KNOWN)
        charts[snapshot.snapshot_id] = build_research_chart(
            snapshot, await publisher.history(snapshot), 120
        ).model_dump(mode="json")
    data = dict(state=state, charts=charts)
    yield data
    for body in data.get("posts", []):
        # A UI mock receipt alone is insufficient: validate the exact browser
        # payload against the immutable original policy and price archives.
        receipt = await ReadingService(
            publisher, clock=lambda: KNOWN + timedelta(minutes=1)
        ).capture(ReadingCaptureRequest.model_validate(body), tenant_id="local", actor_id="qa")
        assert receipt.reader_version == "research-reading-v27"
        assert receipt.fact_ids


def install_fomc(page, data):
    install_research(page, data)
    install_capture(page, data)

    def route(call):
        path = unquote(urlsplit(call.request.url).path)
        if "/reading" in path:
            return call.fallback()
        if path.endswith("/workbench"):
            value = deepcopy(data["state"]["data"])
        elif path.endswith("/fomc-context/BTC"):
            value = data["state"]["fomcContext"]
        elif "/snapshots/" in path and path.endswith("/chart"):
            identity = path.split("/snapshots/", 1)[1].rsplit("/", 1)[0]
            value = data["charts"][identity]
        else:
            value = {}
        call.fulfill(json=value)

    page.route("**/api/v1/research/**", route)


@pytest.mark.parametrize("width,height", [(2560, 1440), (1280, 800)])
def test_fomc_structured_history_save_and_original_worker_replay(fomc_ui, width, height, tmp_path):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            install_fomc(page, fomc_ui)
            worker_tracker(page)
            response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
            assert response.status == 200
            expect(page.locator("[data-fomc-summary]")).to_contain_text("2026-09-16 FOMC")
            open_research_evidence(page)
            page.locator('[data-research-disclosure="fomcDetails"]').click()
            expect(page.locator("#research-fomcDetails-body")).to_be_visible()
            assert page.locator("#research-fomcDetails-body [data-fomc-event]").count() == 1
            # This fixture has two genuine zero-return brackets. Unknowns are
            # covered separately; a known zero must be rendered as flat.
            assert (
                page.locator('#research-fomcDetails-body [data-window-status="observed"]').count()
                == 2
            )
            assert page.locator("#research-fomcDetails-body td b").all_text_contents() == [
                "持平",
                "持平",
            ]
            assert page.locator("#research-fomcDetails-body table th").count() == 4
            page.locator('[data-research-jump="readings"]').click()
            page.locator("[data-reading-save]").click()
            open_saved_reading(page)
            expect(page.locator(".research-reading-capture [data-fomc-summary]")).to_contain_text(
                "2026-09-16 FOMC"
            )
            page.locator(".research-reading-capture > details > summary").click()
            assert (
                page.locator(
                    '.research-reading-capture [data-reason="fomc_history"] [data-fomc-event]'
                ).count()
                == 1
            )
            page.locator("[data-reading-replay]").click()
            expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
            assert page.evaluate("window.readingWorkers") == 0 and not errors
            target = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", str(tmp_path))) / "fomc"
            target.mkdir(parents=True, exist_ok=True)
            page.evaluate("scrollTo({top:0,behavior:'instant'})")
            page.screenshot(path=str(target / f"saved-{width}x{height}.png"), full_page=True)
        finally:
            browser.close()
