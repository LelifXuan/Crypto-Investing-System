"""Published macro placeholders are availability states, not observations."""

from playwright.sync_api import expect, sync_playwright
from test_macro_home_browser import install_home, macro
from test_workbench_browser_contract import BASE_URL, capture_workbench


def test_macro_missing_text_and_zero_are_distinguished():
    payload = macro()
    rates = payload["layers"][0]
    rates["bias"] = "bearish"
    rates["indicators"][0].update(
        value_num=None,
        value_text="unavailable",
        status="source_error",
        direction="bearish",
        is_scored=True,
    )
    markers = [
        "source_unavailable",
        "auth_missing",
        "rate_limited",
        "pending_release",
        "nan",
        "   ",
    ]
    rates["indicators"].extend(
        dict(
            indicator_key=f"placeholder_{index}",
            value_num=None,
            value_text=marker,
            status="source_error",
            direction="bearish",
            is_scored=True,
        )
        for index, marker in enumerate(markers)
    )
    payload["layers"].extend(
        [
            dict(
                layer_key="growth_labor",
                bias="bullish",
                indicators=[
                    dict(
                        indicator_key="nfp",
                        value_num=None,
                        value_text="pending_release",
                        status="pending_release",
                        direction="bullish",
                        is_scored=True,
                    )
                ],
            ),
            dict(
                layer_key="inflation",
                bias="neutral",
                indicators=[
                    dict(
                        indicator_key="cpi_yoy",
                        value_num="0",
                        status="ok",
                        direction="neutral",
                        is_scored=True,
                    )
                ],
            ),
            dict(
                layer_key="liquidity_credit",
                bias="neutral",
                indicators=[
                    dict(
                        indicator_key="tga",
                        value_num=None,
                        value_text="正常",
                        status="ok",
                        direction="neutral",
                        is_scored=True,
                    )
                ],
            ),
        ]
    )
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        install_home(page, {"macro": payload})
        page.goto(BASE_URL + "/monitoring-page", wait_until="domcontentloaded")
        for key in ("effr", "nfp"):
            row = page.locator(f'[data-macro-key="{key}"]').first
            expect(row.locator(".reading-number")).to_have_text("—")
            expect(row).to_contain_text("尚无有效观测")
            expect(row).to_have_attribute("data-tone", "unknown")
        for index in range(len(markers)):
            row = page.locator(f'[data-macro-key="placeholder_{index}"]').first
            expect(row.locator(".reading-number")).to_have_text("—")
            expect(row).to_contain_text("尚无有效观测")
            expect(row).to_have_attribute("data-tone", "unknown")
        expect(page.locator('[data-home-group="rates_policy"]')).to_have_attribute(
            "data-tone", "unknown"
        )
        expect(page.locator('[data-home-group="growth_labor"]')).to_have_attribute(
            "data-tone", "unknown"
        )
        expect(
            page.locator('[data-macro-key="cpi_yoy"]').first.locator(".reading-number")
        ).to_have_text("0")
        expect(
            page.locator('[data-macro-key="tga"]').first.locator(".reading-number")
        ).to_have_text("正常")
        expect(page.locator("#page-root")).not_to_contain_text("pending_release")
        expect(page.locator("#page-root")).not_to_contain_text("unavailable")
        assert not errors
        capture_workbench(page, "macro-home-unavailable-not-observation")
        browser.close()
