"""Match technical chart captions and visible geometry to the published sample."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import analysis_payload, capture_errors, install_fixture


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        chromium = pw.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture
def open_analysis(browser, base_url):
    page = browser.new_page(viewport={"width": 2560, "height": 1440}, reduced_motion="reduce")
    errors = capture_errors(page)
    install_fixture(page, {})

    def load(payload, case):
        page.route("**/api/v1/analysis/bundle?*", lambda route: route.fulfill(json=payload))
        response = page.goto(base_url + "/indicators-page", wait_until="domcontentloaded")
        assert response.status == 200
        page.wait_for_function("""() => window.Chart?.getChart('analysis-volume-chart')
            && Chart.getChart('analysis-rsi-chart')""")
        expect(page.locator("#page-root")).to_have_attribute("data-analysis-fetch-state", "idle")
        expect(page.locator("#analysis-signal-cards.is-stagger-revealing")).to_have_count(0)
        if directory := os.getenv("REFERENCE_SCREENSHOT_DIR"):
            page.screenshot(path=Path(directory) / f"analysis-{case}.png", full_page=True)
        return page

    yield load
    page.close()
    assert not errors, errors


def test_rsi_reference_lines_actually_paint_at_both_advertised_levels(open_analysis):
    page = open_analysis(analysis_payload(), "rsi")
    caption = page.locator("#analysis-rsi-copy").inner_text()
    assert "30" in caption and "70" in caption
    # Compare painted rows with and without the reference plugin. Axis grid lines and
    # RSI itself remain on both renders, so neither can stand in for a missing line.
    fractions = page.evaluate("""() => {
        const chart = Chart.getChart("analysis-rsi-chart");
        const plugin = Chart.registry.getPlugin("referenceLines");
        const draw = plugin.afterDatasetsDraw;
        const {ctx, chartArea: area, currentDevicePixelRatio: scale} = chart;
        const width = Math.floor((area.right - area.left) * scale);
        const capture = () => [30, 70].map(value => {
            const y = Math.round(chart.scales.y.getPixelForValue(value) * scale);
            return ctx.getImageData(Math.ceil(area.left * scale), y - 2, width, 5).data;
        });
        try {
            chart.draw();
            const withLines = capture();
            plugin.afterDatasetsDraw = () => {};
            chart.draw();
            return capture().map((pixels, i) => {
                const changed = new Set();
                pixels.forEach((v, k) => {
                    if (v !== withLines[i][k]) changed.add(Math.floor(k / 4) % width);
                });
                return changed.size / width;
            });
        } finally {
            plugin.afterDatasetsDraw = draw;
            chart.draw();
        }
    }""")
    assert min(fractions) > 0.1, fractions


def test_card_graphics_use_published_values_and_leave_missing_slots_empty(open_analysis):
    payload = analysis_payload()
    n = len(payload["candles"])
    payload["core_indicator_series"].update(
        rsi_14=[60] * (n - 5) + [40, 30, None, 55, 63],
        macd_hist=[None] * (n - 5) + [-2, 0, None, 1, 2],
    )
    payload["secondary_indicator_series"].update(
        bbands_width=["0.0174"] * n,
        kdj_k=["37.5"] * n,
        vwap_50=["643.46"] * n,
    )
    page = open_analysis(payload, "overview")
    cards = page.locator("#analysis-signal-cards")
    expect(cards.locator(".signal-card")).to_have_count(9)
    expect(cards.locator(".eyebrow")).to_have_count(0)
    for field, expected in [("width", 1.74), ("kdj", 37.5), ("vwap", 643.46), ("rsi", 63)]:
        plot = cards.locator(f'[data-viz-kind="{field}"]')
        expect(plot).to_be_visible()
        assert float(plot.get_attribute("data-viz-latest")) == pytest.approx(expected)
    rsi = cards.locator('[data-viz-kind="rsi"]')
    expect(rsi).to_have_attribute("data-viz-points", "23")
    assert rsi.locator(".viz-line").get_attribute("d").count("M") == 2
    # The translucent fill must leave the very same gap as the stroke.
    assert rsi.locator("path[fill]").get_attribute("d").count("M") == 2
    bars = cards.locator('[data-viz-kind="macd"] rect').evaluate_all("""els =>
        els.map(el=>[el.getAttribute("class"),el.x.baseVal.value,el.y.baseVal.value])""")
    assert [b[0] for b in bars] == ["viz-negative", "viz-flat", "viz-positive", "viz-positive"]
    assert bars[0][2] > bars[1][2] > bars[2][2] > bars[3][2]
    assert bars[2][1] - bars[1][1] == pytest.approx(2 * (bars[1][1] - bars[0][1]), abs=0.3)


@pytest.mark.parametrize(
    ("case", "caption"),
    [
        ("normal", "成交量"),
        ("zero", "本根成交量为零"),
        ("gap", "记录不完整"),
        ("short", "样本不足"),
        ("empty-baseline", "基准期没有成交量"),
    ],
)
def test_volume_caption_matches_one_bar_series_and_flags_unusable_samples(
    open_analysis, case, caption
):
    payload = analysis_payload()
    candles = payload["candles"]
    if case == "zero":
        candles[-1]["volume"] = "0"
    elif case == "gap":
        candles[-2]["volume"] = None
    elif case == "short":
        del candles[:-8]
        for group in ("core_indicator_series", "secondary_indicator_series"):
            for series in payload[group].values():
                del series[:-8]
    elif case == "empty-baseline":
        for candle in candles[-25:-5]:
            candle["volume"] = "0"
    page = open_analysis(payload, "volume-" + case)
    if case == "short":
        for key in ("vwap", "kdj", "rsi", "macd"):
            card = page.locator(f'#analysis-signal-cards [data-workbench-id="analysis:{key}"]')
            expect(card.locator(".signal-number")).to_have_text("待确认")
            expect(card.locator(".signal-unit")).to_be_empty()
            expect(card.locator(".signal-viz")).to_have_count(0)
    series = page.evaluate("""() => Chart.getChart('analysis-volume-chart').data.datasets
        .map(d => [d.type, d.label, d.data.slice(-25)])""")
    values = [int(c["volume"]) if c["volume"] is not None else None for c in candles[-25:]]
    assert series == [["bar", "成交量", values]]
    text = page.locator("#analysis-volume-copy").inner_text()
    assert "均量" not in text and caption in text


@pytest.mark.parametrize("mixed", [False, True], ids=["isolated", "line-and-isolated"])
def test_obv_and_cci_render_isolated_points_and_leave_gaps_unconnected(open_analysis, mixed):
    payload = analysis_payload()
    # A flat pair adds one horizontal segment before three isolated values including zero.
    tail = (["9", "9", None] if mixed else []) + ["11", None, "0", None, "121"]
    values = [None] * (len(payload["candles"]) - len(tail)) + tail
    payload["secondary_indicator_series"].update(obv=values, cci_20=values)
    page = open_analysis(payload, "mixed" if mixed else "isolated")
    for kind in ("obv", "cci"):
        viz = page.locator(f"[data-viz-kind={kind}]")
        expect(viz).to_be_visible()
        geometry = viz.evaluate("""el => ({
            dots: [...el.querySelectorAll("svg circle")].filter(c => c.getBBox().width > 0
                && c.checkVisibility({opacityProperty:true, visibilityProperty:true}))
                .map(c => c.cx.baseVal.value).sort((a, b) => a - b),
            length: [...el.querySelectorAll("path.viz-line")]
                .reduce((sum, p) => sum + p.getTotalLength(), 0)
        })""")
        assert len(geometry["dots"]) >= 3, (kind, geometry)
        first, zero, last = geometry["dots"][-3:]
        assert first < zero < last
        assert (zero - first) == pytest.approx(last - zero, abs=0.2)
        # Isolated points are two candle slots apart. The flat pair spans only one slot.
        expected = (last - zero) / 2 if mixed else 0
        assert geometry["length"] == pytest.approx(expected, abs=0.2)
