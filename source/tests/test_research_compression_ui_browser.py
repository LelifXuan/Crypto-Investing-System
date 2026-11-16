"""Browser plugin unavailable: real Chromium flow, then independent server capture."""

import os
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_compression_reading import episode_request
from test_research_publication import publisher as publisher
from test_research_readings_browser import install_capture, open_saved_reading
from test_research_temporal import counts
from test_workbench_browser_contract import BASE_URL

from app.schemas.research_reading import ReadingCaptureRequest
from app.services.research_chart import build_research_chart
from app.services.research_compression_reader import ResearchCompressionService
from app.services.research_readings import ReadingService


@pytest.fixture
async def compression_ui(publisher):
    request, at = await episode_request(publisher, None)
    after = deepcopy(request.inputs)
    before = deepcopy(after)
    before_at = at - timedelta(microseconds=1)
    before["data"]["generated_at"] = before_at.isoformat()
    before["compressionEpisodes"] = {"fourHour": None, "daily": None}
    before["compression"] = (
        await ResearchCompressionService(publisher, clock=lambda: at).read(
            asset="BTC",
            product="SPOT",
            as_of=before_at,
            four_hour_snapshot_id=before["data"]["prices"][1]["snapshot"]["snapshot_id"],
            day_snapshot_id=before["data"]["prices"][0]["snapshot"]["snapshot_id"],
        )
    ).model_dump(mode="json")
    charts = {}
    for v in after["data"]["prices"]:
        source = await publisher.snapshot(v["snapshot"]["snapshot_id"], as_of=at)
        charts[source.snapshot_id] = build_research_chart(
            source, await publisher.history(source), 120
        ).model_dump(mode="json")
    data = {"before": before, "after": after, "charts": charts}
    yield data
    # The browser route only simulates transport. Rebuild its actual captured
    # diagnostic, episode and Chinese output from the immutable fixture archive.
    baseline = await counts(publisher)
    service = ReadingService(publisher, clock=lambda: at + timedelta(minutes=1))
    for post in data.get("posts", []):
        receipt = await service.capture(
            ReadingCaptureRequest.model_validate(post), tenant_id="local", actor_id="browser"
        )
        assert len(receipt.compression_episode_ids) == (0 if data.get("refresh_fail") else 1)
    assert await counts(publisher) == (baseline[0] + len(data.get("posts", [])), baseline[1])


@pytest.mark.parametrize(
    "width,height,refresh_fail",
    [
        (2560, 1440, False),
        (2560, 1600, False),
        (390, 844, False),
        (2560, 1440, True),
    ],
)
def test_diagnostic_record_cutoff_capture_and_offline_replay(
    compression_ui, width, height, refresh_fail, tmp_path
):
    data = compression_ui
    data["refresh_fail"] = refresh_fail
    before, after = data["before"], data["after"]
    data["posted"] = False
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            install_research(page, {})
            install_capture(page, data)

            def route(call):
                parts = urlsplit(call.request.url)
                path, query = unquote(parts.path), parse_qs(parts.query)
                if "/reading" in path:
                    return call.fallback()
                if path.endswith("/workbench"):
                    if data["posted"] and refresh_fail:
                        call.fulfill(status=503, json={"detail": "fixture: refresh unavailable"})
                    else:
                        call.fulfill(json=(after if data["posted"] else before)["data"])
                elif path.endswith("/compression/BTC"):
                    source = after if query["as_of"][0] == after["data"]["generated_at"] else before
                    call.fulfill(json=source["compression"])
                elif path.endswith("/compression-episodes") and call.request.method == "POST":
                    data["posted"] = True
                    data["record_body"] = call.request.post_data_json
                    call.fulfill(
                        status=201,
                        json={
                            "episode": after["compressionEpisodes"]["fourHour"]["episode"],
                            "created": True,
                        },
                    )
                elif path.endswith("/compression-episodes"):
                    known = query["as_of"][0] == after["data"]["generated_at"]
                    episodes = (
                        [after["compressionEpisodes"]["fourHour"]["episode"]]
                        if known and query["timeframe"][0] == "4h"
                        else []
                    )
                    call.fulfill(json={"as_of": query["as_of"][0], "episodes": episodes})
                elif "/compression-episodes/" in path:
                    call.fulfill(json=after["compressionEpisodes"]["fourHour"])
                elif "/snapshots/" in path and path.endswith("/chart"):
                    identity = path.split("/snapshots/", 1)[1].rsplit("/", 1)[0]
                    call.fulfill(json=data["charts"][identity])
                else:
                    call.fulfill(json={})

            page.route("**/api/v1/research/**", route)
            response = page.goto(BASE_URL + "/research-page", wait_until="domcontentloaded")
            assert response.status == 200
            expect(page.locator(".research-context-main")).to_have_attribute(
                "data-reading-version", "research-reading-v27"
            )
            expect(page.locator("[data-compression-focus]")).to_contain_text("14日区间")
            page.get_by_role("button", name="展开判断依据", exact=True).click()
            expect(page.locator('[data-reason="compression"]')).to_contain_text("等窗成交")
            page.get_by_role("button", name="记录此版本箱体", exact=True).click()
            expect(page.locator("[data-compression-receipt]")).to_be_visible()
            expect(page.locator("[data-compression-status]")).to_contain_text(
                "未写入旧判断" if refresh_fail else "纳入刷新后的判断"
            )
            assert data["record_body"]["as_of"] == before["data"]["generated_at"]
            directory = Path(os.getenv("RESEARCH_SCREENSHOT_DIR", str(tmp_path))) / "compression"
            directory.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(directory / f"current-{width}x{height}-{refresh_fail}.png"), full_page=True
            )
            page.get_by_role("button", name="判断留档", exact=True).click()
            page.get_by_role("button", name="保存当前判断", exact=True).click()
            open_saved_reading(page)
            body = data["posts"][-1]
            assert (
                body["inputs"]["data"]["generated_at"]
                == (before if refresh_fail else after)["data"]["generated_at"]
            )
            assert bool(body["inputs"]["compressionEpisodes"]["fourHour"]) != refresh_fail
            expect(page.locator("[data-captured-compression]")).to_contain_text("14日区间")
            page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
            expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
            page.locator(".research-reading-capture details summary").click()
            page.screenshot(
                path=str(directory / f"saved-{width}x{height}-{refresh_fail}.png"), full_page=True
            )
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
            assert errors == []
        finally:
            browser.close()
