"""UI wiring + archived pure-rule replay. Fixture capture is not production proof."""

import hashlib
import os
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from retained_research_components import install_retained_components
from test_research_browser import install_research
from test_workbench_browser_contract import BASE_URL

from app.services.research_reading_rules import content_hash, current_rules


def install_capture(page, data):
    install_retained_components(page)
    rules = current_rules().model_dump(mode="json")
    items = data.setdefault("captures", {})

    def route_readings(route):
        request = route.request
        url = urlsplit(request.url)
        if url.path.endswith("reading-rules"):
            route.fulfill(json=data.get("rules", rules))
        elif request.method == "POST":
            body = request.post_data_json
            data.setdefault("posts", []).append(body)
            identity = "research-reading:" + hashlib.sha256(body["request_id"].encode()).hexdigest()
            receipt = dict(
                reading_id=identity,
                asset=body["inputs"]["asset"],
                product=body["inputs"]["product"],
                recorded_at=body["inputs"]["data"]["generated_at"],
                as_of=body["inputs"]["data"]["generated_at"],
                title=body["output"]["title"],
                reader_version=rules["reader_version"],
                rule_digest=rules["rule_digest"],
                price_snapshot_ids=[
                    p["snapshot"]["snapshot_id"]
                    for p in body["inputs"]["data"]["prices"]
                    if p["snapshot"]
                ],
                fact_ids=[
                    i for i in body["output"]["inputIds"] if not i.startswith("research-price:")
                ],
            )
            items[identity] = {
                "receipt": receipt,
                "artifact": {"request": body, "rules": deepcopy(rules)},
            }
            if data.pop("lost_reply", False):
                route.abort("failed")
            else:
                route.fulfill(status=201, json=receipt)
        elif url.path.endswith("readings"):
            query = parse_qs(url.query)
            values = [
                v["receipt"]
                for v in items.values()
                if v["receipt"]["asset"] == query["asset"][0]
                and v["receipt"]["product"] == query["product"][0]
            ]
            route.fulfill(json={"items": values, "next_cursor": None})
        else:
            route.fulfill(json=items[unquote(url.path.rsplit("/", 1)[-1])])

    page.route("**/api/v1/research/reading**", route_readings)


def open_saved_reading(page):
    """Saving returns to history; reading details require an explicit choice."""
    expect(page.locator("[data-reading-status]")).to_contain_text("已保存当前判断")
    expect(page.locator(".research-reading-capture")).to_have_count(0)
    page.locator("[data-reading-open]").last.click()
    expect(page.locator(".research-reading-capture")).to_be_visible()
    expect(page.locator('[data-reading-open][aria-pressed="true"]')).to_be_focused()


def worker_tracker(page):
    page.add_init_script("""window.readingWorkers=0;const Original=window.Worker;
      window.Worker=class extends Original{
        constructor(...args){super(...args);this.counted=true;window.readingWorkers++;}
        terminate(){if(this.counted){window.readingWorkers--;this.counted=false;}
          return super.terminate();}};""")


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_save_full_reading_replay_original_rules_and_asset_isolation(width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        state = {"history_count": 1000, "window_oi": ("100", "120")}
        install_research(page, state)
        data = {}
        install_capture(page, data)
        worker_tracker(page)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        response = page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        page.wait_for_function(
            "document.querySelector('#research-candle-chart')?.dataset.snapshotId"
        )
        expect(page.locator(".research-funding-takeaway")).to_contain_text("同一 4H")
        title = page.locator(".research-context-main h2").inner_text()
        target = Path(os.environ.get("RESEARCH_SCREENSHOT_DIR", "tests/screenshots"))
        target.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(target / f"reading-current-{width}x{height}.png"), full_page=True)
        expect(page.locator("#research-readings")).to_be_hidden()
        page.get_by_role("button", name="判断留档", exact=True).click()
        # History is a separate view, never a second live market explanation.
        expect(page.locator("#research-context")).to_be_hidden()
        expect(page.locator(".research-main-grid")).to_be_hidden()
        expect(page.locator("#research-coverage")).to_be_hidden()
        expect(page.locator("#research-plans")).to_have_count(0)
        expect(page.locator(".research-reading-capture")).to_have_count(0)
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        expect(page.locator("[data-reading-status]")).to_contain_text("已保存当前判断")
        expect(page.locator(".research-reading-capture")).to_have_count(0)
        page.screenshot(path=str(target / f"reading-list-{width}x{height}.png"), full_page=True)
        open_saved_reading(page)
        expect(page.locator(".research-reading-history-label")).to_have_text("历史判断 · BTC 现货")
        expect(page.locator("#research-context")).to_be_hidden()
        expect(page.locator(".research-reading-capture h3")).to_have_text(title)
        assert len(data["captures"]) == 1
        record = next(iter(data["captures"].values()))
        original = deepcopy(record["artifact"]["request"])
        assert original["output"]["title"] == title
        # Display filtering must not strip immutable replay inputs or diagnostics.
        assert any(r["id"] == "seed_sensitivity" for r in original["output"]["reasons"])
        assert any(r["refs"] for r in original["output"]["reasons"])
        assert original["output"]["version"] == record["receipt"]["reader_version"]
        assert original["inputs"]["observations"]["price"]["status"] == "paired"
        assert "points" not in original["inputs"]["chart"]
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        assert page.evaluate("window.readingWorkers") == 0
        page.get_by_text("当时判断依据", exact=True).click()
        expect(page.locator(".research-reading-capture details")).to_have_attribute("open", "")
        archive = page.locator("#research-readings")
        for internal in (
            record["receipt"]["reading_id"],
            record["receipt"]["reader_version"],
            record["receipt"]["rule_digest"],
            "research-price:",
            "初值敏感度",
        ):
            expect(archive).not_to_contain_text(internal)
        expect(archive.locator(".research-reason-chain small").first).to_contain_text("UTC")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        target = Path(os.environ.get("RESEARCH_SCREENSHOT_DIR", "tests/screenshots"))
        target.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
        assert page.evaluate("scrollY") == 0
        page.screenshot(path=str(target / f"reading-capture-{width}x{height}.png"), full_page=True)
        # Changing current rule discovery cannot replace the artifact's modules.
        data["rules"] = {
            **current_rules().model_dump(mode="json"),
            "reader_version": "research-reading-v99",
        }
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        assert record["artifact"]["request"] == original
        # Deliberately corrupted captured prose is detected by full-output replay.
        record["artifact"]["request"]["output"]["title"] = "Changed browser text"
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        expect(page.locator("#research-readings")).to_be_hidden()
        expect(page.locator("#research-context")).to_be_visible()
        expect(page.locator(".research-main-grid")).to_be_visible()
        expect(page.get_by_role("button", name="判断留档", exact=True)).to_be_focused()
        assert "#readings" not in page.url
        page.get_by_role("button", name="判断留档", exact=True).click()
        expect(page.locator(".research-reading-capture")).to_have_count(0)
        page.locator("[data-reading-open]").click()
        expect(page.locator(".research-reading-capture h3")).to_have_text("Changed browser text")
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算与留档文字不同")
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator("#research-reading-title")).to_have_text("ETH 判断留档")
        expect(page.locator(".research-reading-capture")).to_have_count(0)
        assert page.evaluate("window.readingWorkers") == 0
        assert not errors
        browser.close()


def test_missing_save_reply_retries_exact_payload_and_closing_cancels_worker():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {"history_count": 1000})
        data = {"lost_reply": True}
        install_capture(page, data)
        worker_tracker(page)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"{BASE_URL}/research-page", wait_until="domcontentloaded")
        page.wait_for_function(
            "document.querySelector('#research-candle-chart')?.dataset.snapshotId"
        )
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        expect(page.get_by_role("button", name="重试保存同一判断", exact=True)).to_be_visible()
        page.get_by_role("button", name="重试保存同一判断", exact=True).click()
        open_saved_reading(page)
        expect(page.locator(".research-reading-capture")).to_be_visible()
        assert data["posts"][0] == data["posts"][1] and len(data["captures"]) == 1
        record = next(iter(data["captures"].values()))
        files = record["artifact"]["rules"]["files"]
        files["reasoning.js"] = files["reasoning.js"].replace(
            "export function researchReading(state) {",
            "export function researchReading(state) {"
            "const end=Date.now()+30000;while(Date.now()<end){};",
        )
        record["artifact"]["rules"]["rule_digest"] = content_hash(files)
        page.locator("[data-reading-open]").click()
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        page.wait_for_function("window.readingWorkers===1")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.wait_for_function("window.readingWorkers===0")
        expect(page.get_by_role("button", name="判断留档", exact=True)).to_be_focused()
        assert not errors
        browser.close()


def test_archive_hash_navigation_and_product_scope_never_duplicate_current_view():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_research(page, {"history_count": 1000})
        install_capture(page, {})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"{BASE_URL}/research-page#readings", wait_until="domcontentloaded")
        expect(page.locator("#research-readings")).to_be_visible()
        expect(page.locator("#research-context")).to_be_hidden()
        expect(page.locator(".research-reading-capture")).to_have_count(0)
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        expect(page.locator("#research-context")).to_be_visible()
        page.get_by_role("button", name="判断留档", exact=True).click()
        expect(page.locator("#research-context")).to_be_hidden()
        page.go_back()
        expect(page.locator("#research-context")).to_be_visible()
        expect(page.locator("#research-readings")).to_be_hidden()
        page.go_forward()
        expect(page.locator("#research-readings")).to_be_visible()
        expect(page.locator("#research-context")).to_be_hidden()
        page.locator('[data-product="SWAP"]').click()
        expect(page.locator("#research-readings .research-plan-header")).to_contain_text("永续合约")
        expect(page.locator(".research-reading-capture")).to_have_count(0)
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator("#research-reading-title")).to_have_text("ETH 判断留档")
        expect(page.locator("#research-context")).to_be_hidden()
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        expect(page.locator(".research-chart-head h2")).to_contain_text("ETH")
        expect(page.locator("#research-candle-chart")).to_be_visible()
        expect(page.locator(".research-workbench")).to_have_attribute(
            "data-research-view", "current"
        )
        assert not errors, errors
        browser.close()
