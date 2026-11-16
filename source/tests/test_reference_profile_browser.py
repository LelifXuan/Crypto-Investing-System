"""Reference trends and approximate profile reach the rendered UI.

Browser plugin unavailable: repository Playwright on a caller-owned backend.
Synthetic fixtures exercise rendering; real cropped REST evidence is separate.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import analysis_payload, capture_errors
from test_classic_geometry_contract import candle_reads
from test_command_palette_browser_contract import fixture_api
from test_structure_geometry_browser import install_geometry
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.quant.indicators import bbands_series, ema_series
from app.services.computed_dataset_cache import ComputedDatasetCacheService
from app.services.structure.snapshot_service import StructureSnapshotService


def save_screen(page, name):
    capture_workbench(page, Path(name).stem)


@pytest.mark.parametrize("viewport", [(2560, 1440), (2560, 1600), (390, 844)])
@pytest.mark.parametrize("cache", ["old_full", "new_full", "fallback", "missing_width"])
def test_ema90_curve_colors_vegas_line_and_adx_strength_label(viewport, cache):
    from decimal import Decimal

    payload = analysis_payload()
    rows = [
        SimpleNamespace(**{k: Decimal(c[k]) for k in ("high", "low", "close", "volume")})
        for c in payload["candles"]
    ]
    expected = float(ema_series([c.close for c in rows], 90).series[-1])
    expected_width = float(bbands_series([c.close for c in rows], 20).bandwidth.series[-1]) * 100
    if cache != "fallback":
        service = ComputedDatasetCacheService(None)
        payload["core_indicator_series"] = service._build_indicator_series(rows, "core")
        payload["secondary_indicator_series"] = service._build_indicator_series(rows, "secondary")
        if cache == "old_full":
            payload["core_indicator_series"].pop("ema_90")
        # A cache's legacy EMA120 must never be relabeled as EMA90.
        payload["core_indicator_series"]["ema_120"] = ["90000"] * len(rows)
        if cache == "missing_width":
            payload["secondary_indicator_series"]["bbands_width"][-1] = None
    else:
        payload["secondary_indicator_series"] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})

        def api(route):
            if "/analysis/bundle" in route.request.url:
                route.fulfill(json=payload)
            else:
                fixture_api(route)

        page.route("**/api/v1/**", api)
        errors = capture_errors(page)
        response = page.goto(BASE_URL + "/indicators-page", wait_until="domcontentloaded")
        assert response.status == 200
        page.wait_for_function(
            "window.Chart?.getChart(document.querySelector('#analysis-vegas-chart'))"
        )
        curves = page.evaluate("""() => {
          const data=id=>Chart.getChart(document.getElementById(id)).data.datasets.map(d=>
            ({label:d.label,color:d.borderColor,width:d.borderWidth,last:d.data.at(-1)}));
          return {ema:data('analysis-price-chart'),vegas:data('analysis-vegas-chart')};
        }""")
        emas = {d["label"]: d for d in curves["ema"]}
        assert "EMA120" not in emas
        assert emas["EMA90"]["last"] == pytest.approx(expected, rel=1e-12)
        assert [emas[k]["color"] for k in ("EMA30", "EMA60", "EMA90")] == [
            "#d9534f",
            "#d3aa18",
            "#3979d6",
        ]
        signal = next(d for d in curves["vegas"] if d["label"] == "EMA12")
        assert signal["width"] == 3.2
        assert signal["color"].replace(" ", "") == "rgba(233,150,150,0.55)"
        expect(page.locator("#analysis-vegas-copy")).to_contain_text("周期不足")
        adx = page.locator('[data-workbench-id="analysis:adx"]')
        assert adx.locator("[data-signal-tone]").inner_text() in (
            "趋势强",
            "趋势弱",
            "强度过渡",
            "待确认",
        )
        volatility = page.locator(
            '#analysis-signal-cards [data-workbench-id="analysis:volatility"]'
        )
        if cache == "missing_width":
            expect(volatility.locator(".signal-number")).to_contain_text("待确认")
            expect(volatility.locator("[data-signal-tone]")).to_have_text("读数不全")
        else:
            percent = volatility.locator(".signal-number").inner_text().split("%")[0]
            assert float(percent.replace(",", "")) == pytest.approx(round(expected_width, 2))
            expect(volatility.locator(".signal-copy")).to_have_text(
                "波动" + volatility.locator("[data-signal-tone]").inner_text() + "。"
            )
        expect(page.locator("body")).not_to_contain_text("这里只描述当前水平")
        expect(page.locator("body")).not_to_contain_text("排列与价格位置分开核验")
        expect(page.locator("body")).not_to_contain_text("方向仍结合价格结构判断")
        expect(page.locator("body")).not_to_contain_text("尚不能确认空头趋势")
        expect(page.locator("body")).not_to_contain_text("情绪未到极端区")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        save_screen(page, f"reference-ema90-{cache}-{viewport[0]}x{viewport[1]}.png")
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("viewport", [(2560, 1440), (2560, 1600), (390, 844)])
@pytest.mark.parametrize("kind", ["ready", "zero", "flat", "ambiguous"])
def test_profile_missingness_and_approximation_in_chart_and_folded_reasons(viewport, kind):
    from decimal import Decimal

    candles = candle_reads("rectangle_range")
    drawable = kind in {"ready", "ambiguous"}
    if kind != "ready":
        candles = [
            c.model_copy(
                update={"volume": Decimal(0)}
                if kind == "zero"
                else {
                    "open": Decimal(105),
                    "high": Decimal(110),
                    "low": Decimal(100),
                    "close": Decimal(109),
                }
                if kind == "ambiguous"
                else {k: Decimal("0.000001") for k in ("open", "high", "low", "close")}
            )
            for c in candles
        ]
    payload = (
        StructureSnapshotService(None)
        ._build_bundle_from_candles(
            "hype-usdt-perp",
            "4h",
            candles,
            cache_state="fresh",
            include_geometry=True,
        )
        .model_dump(mode="json")
    )
    profile = next(item for item in payload["snapshot"]["systems"] if item["system"] == "profile")
    assert profile["status"] == ("observed" if drawable else "unavailable")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        install_geometry(page, payload)
        errors = capture_errors(page)
        response = page.goto(BASE_URL + "/structure-page", wait_until="domcontentloaded")
        assert response.status == 200
        expect(page.locator(".structure-chart-svg")).to_be_visible()
        expect(page.locator(".structure-systems-evidence")).to_be_visible()
        card = page.locator(".structure-system-merge").last
        if drawable:
            expect(card).to_contain_text("近似参考")
            expect(card).to_contain_text("按 K 线高低区间均匀分配成交量")
            expect(page.locator(".structure-profile-label")).to_have_count(3)
            if kind == "ambiguous":
                expect(card).to_contain_text("并列")
                expect(card).to_contain_text("待确认")
                assert profile["weight"] == profile["weighted_contribution"] == 0
        else:
            expect(card).to_contain_text("待确认")
            expect(card).to_contain_text("数据不足")
            expect(page.locator(".structure-profile-label")).to_have_count(0)
            assert profile["weight"] == profile["weighted_contribution"] == 0
        expect(card).not_to_contain_text("已识别")
        assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
        save_screen(page, f"reference-profile-{kind}-{viewport[0]}x{viewport[1]}.png")
        assert not errors, errors
        browser.close()
