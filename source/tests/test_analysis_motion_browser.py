"""Technical indicators keep their layout through a delayed symbol switch."""

import pytest
from playwright.sync_api import expect, sync_playwright
from reference_fixtures import install_spot_fixtures
from test_analysis_workbench import capture_errors, install_fixture


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
def test_delayed_indicator_switch_preserves_positions_without_an_animation_wave(base_url, motion):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion=motion)
        errors = capture_errors(page)
        install_fixture(page, {})
        install_spot_fixtures(page)
        pending = []
        page.route("**/analysis/bundle?*", lambda route: pending.append(route))
        root = page.locator("#page-root")

        def resolve():
            pending.pop().fallback()
            expect(root).to_have_attribute("data-analysis-fetch-state", "idle")
            page.wait_for_function(
                "() => Chart.getChart('analysis-price-chart')?.data.labels.length"
            )

        with page.expect_request("**/analysis/bundle?*"):
            response = page.goto(base_url + "/stocks/indicators?instrument=xmu-usdt&timeframe=1d")
        assert response.status == 200
        # Record intermediate frame positions too. A final screenshot alone
        # cannot catch a transient jump or a second entrance animation.
        page.evaluate("""() => {
            window.sampleFrames = [];
            const observe = () => {
                const cards = document.querySelector("#analysis-signal-cards");
                const plot = document.querySelector(".analysis-chart-ema .chart-wrap");
                const pos = e => Math.round(e.getBoundingClientRect().top + scrollY);
                sampleFrames.push({plot: pos(plot), cards: [...cards.children].map(pos),
                    animations: document.querySelector("#page-root").getAnimations({subtree:true})
                        .map(a => a.animationName).filter(Boolean)});
                requestAnimationFrame(observe);
            };
            observe();
        }""")
        resolve()
        button = page.locator('.instrument-pill[data-instrument-id="xamd-usdt"]')
        with page.expect_request("**/analysis/bundle?*"):
            button.click()
        expect(page.locator(".analysis-skeleton-card")).to_have_count(9)
        expect(
            page.locator(".analysis-chart-grid canvas, #analysis-signal-cards .signal-number")
        ).to_have_count(0)
        expect(page.locator(".analysis-chart-grid .chart-skeleton")).to_have_count(6)
        expect(page.locator(".analysis-chart-grid .chart-skeleton-candle")).to_have_count(0)
        expect(page.locator("#analysis-statusbar .status-banner")).to_have_count(1)
        page.wait_for_timeout(350)
        resolve()
        page.wait_for_timeout(280)
        frames = page.evaluate("sampleFrames")
        assert all(len(f["cards"]) == 9 for f in frames)
        for key in ["plot", *range(9)]:
            values = [f["plot"] if key == "plot" else f["cards"][key] for f in frames]
            assert max(values) - min(values) <= 1, (key, min(values), max(values))
        names = {name for f in frames for name in f["animations"]}
        assert not names.intersection({"cardFadeUp", "candleBreath", "skeletonShimmer"})
        assert max(len(f["animations"]) for f in frames) <= 8
        if motion == "reduce":
            assert not any(n.startswith("analysis") for n in names)
        else:
            assert "analysisReadPending" in names
            assert "analysisReadIn" in names
        assert not any(n.startswith("analysis") for n in frames[-1]["animations"])
        assert not errors
        browser.close()
