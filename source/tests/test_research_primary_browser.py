"""Synthetic projections test UI wiring; canonical inputs have separate tests.

Browser plugin not available: project Playwright with an owned isolated backend.
"""

import pytest
from playwright.sync_api import expect, sync_playwright
from test_research_browser import install_research
from test_research_readings_browser import install_capture, open_saved_reading
from test_workbench_browser_contract import capture_workbench


def install_primary(page, *, vegas="mixed"):
    data = {"history_count": 1000}
    install_research(page, data)
    for market in data["price_markets"].values():
        for view in market["prices"]:
            if view["series"]["timeframe"] != "4h":
                continue
            system = view["trend_systems"]
            ema = "bullish_alignment" if view["series"]["asset"] == "ETH" else "bearish_alignment"
            if vegas != "mixed":
                ema = "bearish_alignment" if vegas == "bullish_alignment" else "bullish_alignment"
            system.update(
                ema_direction=ema,
                vegas_direction=vegas,
                combined_direction="mixed" if vegas == "mixed" else "conflict",
                confirmed=False,
            )
    return data


@pytest.mark.parametrize("width,height", [(2560, 1440), (2560, 1600), (390, 844)])
def test_mixed_primary_systems_have_nested_horizons_and_replay(base_url, width, height):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        install_primary(page)
        archive = {}
        install_capture(page, archive)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        response = page.goto(f"{base_url}/research-page", wait_until="domcontentloaded")
        assert response.status == 200
        context = page.locator("#research-context")
        expect(page.locator("[data-reading-version]")).to_have_attribute(
            "data-reading-version", "research-reading-v27"
        )
        expect(page.locator('[data-research-horizon="4h"]')).to_contain_text(
            "EMA 空头排列 · VEGAS 纠缠"
        )
        expect(context).not_to_contain_text("先等 4H EMA 与 VEGAS 排列一致")
        expect(page.locator("[data-research-horizon]")).to_have_count(3)
        expect(page.locator('[data-research-horizon="1w"]')).to_have_attribute(
            "data-horizon-role", "primary"
        )
        expect(page.locator("#research-hypotheses")).not_to_contain_text("执行许可")
        expect(page.locator("[data-macro-reading]")).to_have_text("—")
        page.get_by_role("button", name="展开判断依据", exact=True).click()
        expect(page.locator("#research-reasoning-body")).to_contain_text("主系统状态与情景分支")
        expect(page.locator("#research-reasoning-body")).not_to_contain_text("不生成方向许可")
        capture_workbench(page, f"primary-transition-expanded-{width}x{height}")
        page.get_by_role("button", name="判断留档", exact=True).click()
        page.get_by_role("button", name="保存当前判断", exact=True).click()
        open_saved_reading(page)
        post = archive["posts"][0]
        assert post["output"]["version"] == "research-reading-v27"
        assert post["output"]["primaryContext"]["fourHour"]["filter"] == "none"
        assert "先等 4H EMA 与 VEGAS 排列一致" not in post["output"]["next"]
        page.get_by_role("button", name="按留档规则离线重算", exact=True).click()
        expect(page.locator("[data-reading-verification]")).to_contain_text("重算一致")
        capture_workbench(page, f"primary-transition-captured-{width}x{height}")
        page.get_by_role("button", name="返回当前研究", exact=True).click()
        page.locator('[data-research-asset="ETH"]').click()
        expect(page.locator('[data-research-horizon="4h"]')).to_contain_text(
            "EMA 多头排列 · VEGAS 纠缠"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert errors == []
        browser.close()


@pytest.mark.parametrize(
    "vegas,filtered", [("bullish_alignment", "不看空"), ("bearish_alignment", "不看多")]
)
def test_complete_vegas_filter_remains_visible_when_ema_disagrees(base_url, vegas, filtered):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_primary(page, vegas=vegas)
        page.goto(f"{base_url}/research-page", wait_until="domcontentloaded")
        expect(page.locator(".research-system-status")).to_have_count(0)
        expect(page.locator('[data-research-horizon="4h"]')).to_contain_text(filtered)
        expect(page.locator('[data-research-horizon="4h"]')).to_have_attribute(
            "data-horizon-blocked", "true"
        )
        expect(page.locator("#research-context")).not_to_contain_text(
            "先等 4H EMA 与 VEGAS 排列一致"
        )
        capture_workbench(page, f"primary-complete-filter-{vegas}")
        browser.close()
