"""Exercise the stock UI with deterministic market responses and a caller-owned server."""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from test_analysis_workbench import analysis_payload, capture_errors, install_fixture
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import BASE_URL, capture_workbench


def test_switch_to_short_history_stock_rejects_old_spot_and_perpetual_prices():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = capture_errors(page)
        reads = []
        bar_count = 3
        install_fixture(page, {})

        def respond(route):
            url = urlsplit(route.request.url)
            instrument = parse_qs(url.query)["instrument_id"][0]
            reads.append((url.path, instrument))
            now = datetime.now(UTC).isoformat()
            if url.path.endswith("/latest"):
                # When ANT is selected the source still returns MU. Neither
                # this old quote nor the bundle's mark should appear.
                route.fulfill(
                    json={
                        "instrument_id": "xmu-usdt",
                        "price_kind": "last",
                        "price": "123.45",
                        "state": "fresh",
                        "ts_event": now,
                    }
                )
                return
            body = analysis_payload()
            if instrument == "xant-usdt":
                body = {
                    "candles": body["candles"][:bar_count],
                    "cache_state": "fresh",
                    "status": "ready",
                }
            if url.path.endswith("/structure/tab/bundle"):
                snapshot = structure_payload()["snapshot"]
                snapshot.update(
                    instrument_id=instrument,
                    timeframe="1w",
                    classic_patterns={"reversals": [], "reversal_observations": []},
                    geometry=[],
                    active_items=[],
                )
                body["snapshot"] = snapshot
            body["instrument_id"] = instrument
            body["mark"] = {"mark_price": "999", "ts_event": now}
            route.fulfill(json=body)

        for endpoint in ("analysis/bundle", "structure/tab/bundle", "market-prices/*/latest"):
            page.route("**/api/v1/" + endpoint + "?**", respond)
        response = page.goto(BASE_URL + "/stocks/indicators?instrument=xmu-usdt&timeframe=1w")
        assert response.status == 200
        expect(page.locator(".instrument-pill strong")).to_have_text(
            ["MU", "WDC", "AMD", "NVDA", "ANT"]
        )
        expect(page.locator("#analysis-mark-price")).to_have_text("123.45")
        expect(page.locator("#analysis-statusbar .regime-action")).to_have_attribute(
            "href", "/stocks/structure?instrument=xmu-usdt&timeframe=1w"
        )
        page.locator('.instrument-pill[data-instrument-id="xant-usdt"]').click()
        expect(page.locator("#analysis-statusbar")).to_contain_text("样本较少")
        expect(page.locator("#analysis-quote-title")).to_have_text("现货最新成交价")
        expect(page.locator("#analysis-quote-source")).to_contain_text("XANT-USDT")
        expect(page.locator("#analysis-mark-price")).to_have_text("—")
        expect(page.locator("#analysis-mark-freshness")).to_have_text("尚无报价")
        ema = page.locator('[data-workbench-id="analysis:ema-trend"]')
        expect(ema.locator(".signal-number")).to_have_text("待确认")
        expect(ema.locator(".signal-unit")).to_be_empty()
        expect(page.locator("#analysis-vegas-chart")).to_have_attribute(
            "aria-label", "暂无可绘制的均线"
        )
        page.wait_for_function("window.Chart?.getChart('analysis-boll-chart')")
        assert page.evaluate("""() => {
          const series=id=>Chart.getChart('analysis-'+id+'-chart').data.datasets;
          return series('price')[0].data.length===3 &&
            [...series('price').slice(1),...series('vegas'),...series('boll').slice(1)]
              .every(d=>d.data.length===3 && d.data.every(x=>x===null));
        }""")
        capture_workbench(page, "stock-short-indicators")
        page.locator('a[href="/stocks/structure"]').click()
        expect(page.locator(".structure-main-head h2")).to_contain_text("ANT · 1w")
        notes = page.locator("#structure-search-notes")
        expect(notes).to_contain_text("历史不足")
        expect(notes).to_contain_text("M 顶与 W 底至少需要 7 根")
        expect(notes).not_to_contain_text("暂无进行中")
        expect(notes).not_to_contain_text("暂无有效形态")
        summary = page.locator("#structure-summary-panel")
        expect(summary).to_contain_text("已收盘 3 / 40 根")
        expect(summary).not_to_contain_text("未形成主图形态")
        expect(page.locator(".structure-price-guide")).to_contain_text("经典图形待确认")
        expect(page.locator(".structure-chart-svg")).to_be_visible()
        capture_workbench(page, "stock-short-structure")
        bar_count = 1
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#structure-summary-panel")).to_contain_text("已收盘 1 / 40 根")
        point = page.locator("circle[data-structure-close-line]")
        page.locator('[data-structure-price-mode="line"]').click()
        expect(point).to_be_visible()
        assert point.evaluate("p => p.getBBox().width >= 6 && p.getBBox().height >= 6")
        expect(point.locator("title")).to_contain_text("UTC · 收")
        page.locator('[data-structure-price-mode="candles"]').click()
        expect(point).to_have_count(0)
        expect(page.locator(".structure-candle")).to_have_count(1)
        assert ("/api/v1/market-prices/quotes/latest", "xant-usdt") in reads
        assert ("/api/v1/structure/tab/bundle", "xant-usdt") in reads
        assert not any("/marks/" in path for path, _ in reads)
        assert not errors
        browser.close()


def test_single_bar_and_first_mature_curve_then_return_to_short_history():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        install_fixture(page, {})
        errors = capture_errors(page)

        def respond(route):
            instrument = parse_qs(urlsplit(route.request.url).query)["instrument_id"][0]
            count = {"xant-usdt": 1, "xwdc-usdt": 12, "xnvda-usdt": 26, "xamd-usdt": 101}[
                instrument
            ]
            candles = analysis_payload()["candles"][:count]
            if count == 101:
                candles[30]["volume"] = None
            if count == 26:
                candles[-6]["volume"] = "4000"
                candles[-1]["volume"] = "0"
            route.fulfill(
                json={
                    "candles": candles,
                    "cache_state": "fresh",
                    "instrument_id": instrument,
                    "status": "ready",
                }
            )

        page.route("**/api/v1/analysis/bundle?**", respond)
        response = page.goto(BASE_URL + "/stocks/indicators?instrument=xant-usdt&timeframe=1w")
        assert response.status == 200
        obv = page.locator('[data-workbench-id="analysis:obv"] .signal-number')
        vegas = page.locator("#analysis-vegas-chart")
        price = page.locator("#analysis-price-chart")
        expect(obv).to_have_text("待确认")
        expect(vegas).to_have_attribute("aria-label", "暂无可绘制的均线")
        page.wait_for_function("window.Chart?.getChart('analysis-vegas-chart')")
        assert price.evaluate("c=>Chart.getChart(c).data.datasets[0].pointRadius") > 0
        capture_workbench(page, "stock-one-candle")
        page.locator('[data-instrument-id="xwdc-usdt"]').click()
        expect(vegas).to_have_attribute("aria-label", "Vegas 通道图")
        page.wait_for_function(
            "window.Chart?.getChart('analysis-vegas-chart')?.data.labels.length===12"
        )
        assert vegas.evaluate("""c=>{
            const [line,...rest]=Chart.getChart(c).data.datasets;
            return line.pointRadius>0 && line.data.slice(0,11).every(x=>x===null)
              && Number.isFinite(line.data[11]) && rest.every(d=>d.data.every(x=>x===null));
        }""")
        assert vegas.evaluate(
            "c => Chart.getChart(c).legend.legendItems.map(item => item.text)"
        ) == ["EMA12"]
        assert price.evaluate(
            "c => Chart.getChart(c).legend.legendItems.map(item => item.text)"
        ) == ["收盘价", "EMA6"]
        capture_workbench(page, "stock-first-ema12")
        page.locator('[data-instrument-id="xnvda-usdt"]').click()
        expect(page.locator("#analysis-volume-copy")).to_contain_text("本根成交量为零")
        expect(page.locator('[data-workbench-id="analysis:kdj"] .signal-unit')).to_contain_text(
            "J 可越界"
        )
        page.locator('[data-instrument-id="xamd-usdt"]').click()
        page.wait_for_function(
            "window.Chart?.getChart('analysis-price-chart')?.data.labels.length===101"
        )
        expect(obv).to_have_text("—")
        assert price.evaluate("""c=>{
            const [v50,v100]=Chart.getChart(c).data.datasets.slice(4);
            return v50.data[79]===null && Number.isFinite(v50.data[80])
              && v100.data.every(x=>x===null);
        }""")
        page.locator('[data-instrument-id="xant-usdt"]').click()
        expect(vegas).to_have_attribute("aria-label", "暂无可绘制的均线")
        expect(obv).to_have_text("待确认")
        assert not errors
        browser.close()
