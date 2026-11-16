"""Decision-first drawer: one read, published LKG, refresh and cancellation."""

import os
from copy import deepcopy
from dataclasses import asdict
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect, sync_playwright
from test_strategy_fifteen_drawers_browser import EXECUTION, _payload

from app.api.v1.endpoints.strategy import _degraded_payload
from app.services.strategy_unified.opportunity_scanner import _extract_scan_item

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8002").rstrip("/")


def _scan(payload):
    iid = payload["instrument_id"]
    return {
        "matrix": [
            asdict(_extract_scan_item(payload, iid, iid.split("-")[0].upper(), tf))
            for tf in EXECUTION
        ],
        "ranked": [],
        "timeframes": list(EXECUTION),
        "cache_meta": {"source": "cache"},
    }


@pytest.mark.parametrize("viewport", [(2560, 1440), (1280, 800), (768, 1024)])
def test_drawer_reads_only_strategy_and_prioritizes_prices(viewport, tmp_path):
    payload = _payload("btc")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=dict(zip(("width", "height"), viewport, strict=True)))
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_api(route):
            url = route.request.url
            route.fulfill(
                json=_scan(payload)
                if "/strategy/scan" in url
                else payload
                if "/strategy/unified" in url
                else {}
            )

        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
        page.locator(".scan-cell-btn").first.wait_for()
        # Instrument the actual drawer boundary: unrelated boot prefetches are
        # excluded, and any auxiliary request attempted by the loader throws.
        page.evaluate("""async () => {
          const {api} = await import('/static/core/api.js');
          window.drawerAux = [];
              const names = ['getMonitoringDashboard',
                'getBtcDerivativesDashboard', 'getMacroOverview'];
              for (const name of names) {
                const original = api[name];
                api[name] = (...args) => {
                  if (new Error().stack.includes('loadStrategy')) {
                    window.drawerAux.push(name);
                    throw new Error('Auxiliary endpoint unavailable');
                  }
                  return original.apply(api, args);
                };
          }
        }""")
        page.locator('.scan-cell-btn[data-timeframe="4h"]').click()
        opportunity = page.locator(".strategy-period-opportunity")
        expect(opportunity).to_be_visible(timeout=2000)
        expect(opportunity.locator('[data-plan-metric="entry"] dd')).to_have_text("102.00 – 103.00")
        expect(opportunity.locator('[data-plan-metric="rr"] dd')).to_have_text("3.00:1")
        assert page.evaluate("window.drawerAux") == []
        assert page.locator("#strategy-detail-body details[open]").count() == 0
        assert "DATA ACCESS" not in page.locator("#strategy-detail-body").inner_text()
        assert page.locator("#strategy-detail-panel").evaluate("el=>el.scrollWidth<=el.clientWidth")
        for detail in page.locator("#strategy-detail-body details").all():
            detail.evaluate("el=>el.open=true")
        expect(opportunity.locator(".strategy-evidence-columns")).to_be_visible()
        page.screenshot(path=str(tmp_path / f"drawer-{viewport[0]}-expanded.png"), full_page=True)
        page.keyboard.press("Escape")
        expect(page.locator("#strategy-detail-panel")).to_have_count(0)
        assert not errors
        browser.close()


@pytest.mark.parametrize("mode", ["complete", "close", "lagged"])
def test_drawer_rebuild_preserves_lkg_then_accepts_new_identity(tmp_path, mode):
    payload = _payload("btc")
    refreshed = deepcopy(payload)
    refreshed["snapshot_key"] = "browser:new-published-key"
    refreshed["opportunity_decisions"]["4h"]["entry_zone"] = ["202", "203"]
    refreshed["opportunity_decisions"]["4h"].update(
        invalidation_price="198", take_profit_1="215", horizon_target="245"
    )
    state = {"pending": False, "jobs": 0, "reads": 0, "publication_reads": 0, "forced": False}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_api(route):
            url = route.request.url
            if "/strategy/scan" in url:
                result = _scan(payload)
            elif "/refresh-jobs/drawer-job" in url:
                state["jobs"] += 1
                result = {
                    "job_id": "drawer-job",
                    "status": "success" if state["jobs"] >= 2 else "running",
                    "poll_after_ms": 250,
                }
            elif "/strategy/unified" in url:
                assert parse_qs(urlparse(url).query).get("force") != ["true"]
                state["reads"] += 1
                if state["pending"] and state["jobs"] < 2:
                    result = _degraded_payload(
                        "btc-usdt-perp", reason="strategy_unified_forced_rebuild"
                    )
                    result["refresh_job"] = {
                        "job_id": "drawer-job",
                        "status": "running",
                        "poll_after_ms": 250,
                    }
                else:
                    result = refreshed if state["jobs"] >= 2 else payload
                    if state["jobs"] >= 2:
                        state["publication_reads"] += 1
                        if mode == "lagged" and state["publication_reads"] == 1:
                            result = payload
            else:
                result = {}
            route.fulfill(json=result)

        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
        page.locator('.scan-cell-btn[data-timeframe="4h"]').click()
        entry = page.locator('[data-plan-metric="entry"] dd')
        expect(entry).to_have_text("102.00 – 103.00")
        page.locator(".strategy-plan-evidence summary").click()
        state["pending"] = True
        page.evaluate("window.dispatchEvent(new Event('online'))")
        expect(page.locator(".strategy-opportunity-status")).to_have_text("旧快照 · 等待更新")
        expect(page.locator("#strategy-detail-title")).to_contain_text("旧计划待更新")
        expect(entry).to_have_text("102.00 – 103.00")
        expect(page.locator(".strategy-period-gate")).to_have_attribute(
            "data-trade-eligible", "false"
        )
        if mode == "close":
            page.keyboard.press("Escape")
            before = (state["jobs"], state["reads"])
            page.wait_for_timeout(1500)
            assert (state["jobs"], state["reads"]) == before
            assert not errors
            browser.close()
            return
        if mode == "lagged":
            expect(page.locator("#strategy-detail-refresh")).to_contain_text("新快照尚未读到")
            expect(entry).to_have_text("102.00 – 103.00")
            expect(page.locator(".strategy-period-gate")).to_have_attribute(
                "data-trade-eligible", "false"
            )
        expect(entry).to_have_text("202.00 – 203.00", timeout=10000)
        expect(page.locator(".strategy-plan-evidence")).to_have_attribute("open", "")
        expect(page.locator(".strategy-period-gate")).to_have_attribute(
            "data-trade-eligible", "true"
        )
        expect(page.locator("#strategy-detail-panel")).to_be_visible()
        assert "UTC" in page.locator(".strategy-detail-provenance").inner_text()
        page.screenshot(path=str(tmp_path / "drawer-new-snapshot.png"), full_page=True)
        page.keyboard.press("Escape")
        before = (state["jobs"], state["reads"])
        page.wait_for_timeout(1200)
        assert (state["jobs"], state["reads"]) == before
        assert not state["forced"] and not errors
        browser.close()


@pytest.mark.parametrize("scenario", ["failure_retry", "close_reopen"])
def test_failed_or_late_reads_cannot_replace_another_drawer(scenario):
    payload, eth = _payload("btc"), _payload("eth")
    scan = _scan(payload)
    scan["matrix"] += _scan(eth)["matrix"]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route(
            "**/api/v1/**",
            lambda route: route.fulfill(json=scan if "/strategy/scan" in route.request.url else {}),
        )
        page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
        page.locator(".scan-cell-btn").first.wait_for()
        page.evaluate(
            """async ({scenario,btc,eth}) => {
              const {api} = await import('/static/core/api.js');
              const original = api.getUnifiedStrategy;
              window.detailReads = 0;
              api.getUnifiedStrategy = (iid, options) => {
                if (!new Error().stack.includes('loadStrategy')) {
                  return original.call(api, iid, options);
                }
                window.detailReads += 1;
                if (scenario === 'failure_retry' && window.detailReads === 1) {
                  return Promise.reject(new Error('快照暂时不可读'));
                }
                if (scenario === 'close_reopen' && window.detailReads === 1) {
                  return new Promise(resolve => { window.resolveOldDetail = () => resolve(btc); });
                }
                return Promise.resolve(iid.startsWith('eth') ? eth : btc);
              };
            }""",
            {"scenario": scenario, "btc": payload, "eth": eth},
        )
        page.locator('.scan-cell-btn[data-instrument="btc-usdt-perp"][data-timeframe="4h"]').click()
        if scenario == "failure_retry":
            expect(page.locator("#strategy-detail-body")).to_contain_text("系统将自动重读")
            expect(page.locator("#strategy-detail-title")).to_have_text("策略暂不可读")
            assert page.locator(".strategy-period-opportunity").count() == 0
            page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(page.locator(".strategy-period-opportunity")).to_be_visible()
        else:
            page.locator("#strategy-detail-close").click()
            page.locator(
                '.scan-cell-btn[data-instrument="eth-usdt-perp"][data-timeframe="4h"]'
            ).click()
            expect(page.locator(".strategy-period-opportunity")).to_have_attribute(
                "data-opportunity-id", "eth-usdt-perp:4h"
            )
            page.evaluate("window.resolveOldDetail()")
            page.wait_for_timeout(200)
            expect(page.locator(".strategy-period-opportunity")).to_have_attribute(
                "data-opportunity-id", "eth-usdt-perp:4h"
            )
        assert page.evaluate("window.detailReads") == 2
        assert not errors
        browser.close()


def test_price_unavailable_is_availability_not_no_opportunity():
    from app.services.strategy_unified.price_guard import _block_cached_strategy_for_price

    payload = _payload("btc")
    scan = _scan(payload)
    blocked = _block_cached_strategy_for_price(
        deepcopy(payload), status="PRICE_UNAVAILABLE", message="实时价格暂不可用"
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})

        def route_api(route):
            url = route.request.url
            route.fulfill(
                json=scan
                if "/strategy/scan" in url
                else blocked
                if "/strategy/unified" in url
                else {}
            )

        page.route("**/api/v1/**", route_api)
        page.goto(f"{BASE_URL}/strategy-page", wait_until="domcontentloaded")
        page.locator('.scan-cell-btn[data-timeframe="4h"]').click()
        expect(page.locator("#strategy-detail-title")).to_contain_text("数据待更新")
        expect(page.locator(".strategy-opportunity-status")).to_have_text("行情暂不可用")
        expect(page.locator(".strategy-period-opportunity h2")).to_have_text("执行数据待更新")
        assert page.locator(".strategy-plan-prices").count() == 0
        assert "PRICE_UNAVAILABLE" not in page.locator("#strategy-detail-body").inner_text()
        browser.close()
