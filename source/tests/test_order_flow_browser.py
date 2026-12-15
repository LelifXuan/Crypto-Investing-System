"""The reference chart and independent OKX panel never share levels or timeframes."""

from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from test_order_flow_analysis import BASE, HOUR, calc, candle, sample
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import BASE_URL, capture_workbench


def test_chart_shortcut_and_independent_flow_period():
    payload = structure_payload()
    snapshot = payload["snapshot"]
    snapshot.update(timeframe="4h", instrument_id="xmu-usdt")
    anchors = [
        dict(time=payload["candles"][i]["ts_open"], price=price, role=role)
        for i, price, role in [
            (166, "121", "first_extreme"),
            (188, "114", "neckline"),
            (217, "119", "second_extreme"),
        ]
    ]
    snapshot["classic_patterns"].update(
        reversals=[],
        reversal_observations=[
            dict(
                pattern_type="double_top",
                stage="retested",
                variant="left_higher",
                anchors=anchors,
                confirmation_time="2026-08-10T10:00:00Z",
                neckline_band={"low": "114", "high": "117"},
                refinement=dict(
                    timeframe="1h",
                    status="refined",
                    low="115",
                    high="116",
                    sensitive=True,
                    left={"role": "support"},
                    right={"role": "resistance"},
                ),
            )
        ],
    )
    source = sample([100, 102, 99, 97, 103])
    source.candles[3] = candle(BASE + 3 * HOUR, 97, opening=99)
    flow = calc(source).model_dump(mode="json")
    flow.update(timeframe="4h", lower_timeframe="15m", band_timeframe="1h")
    periods = []

    def serve(route):
        query = parse_qs(urlsplit(route.request.url).query)
        assert query["instrument_id"] == ["xmu-usdt"]
        tf = query["timeframe"][0]
        periods.append(tf)
        if tf == "4h":
            route.fulfill(json=flow if len(periods) == 1 else dict(flow, status="stale"))
        else:
            route.fulfill(
                json=dict(flow, timeframe=tf, status="unavailable", message="来源待核验", bars=[])
            )

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/api/v1/structure/tab/bundle?*", lambda route: route.fulfill(json=payload))
        page.route("**/api/v1/analysis/order-flow?*", serve)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=4h").status == 200
        )
        expect(page.locator("[data-neckline-variant]")).to_contain_text("左峰较高")
        expect(page.locator("[data-neckline-band] rect")).to_have_count(2)
        expect(page.locator("[data-neckline-variant]")).to_contain_text("1h 内带")
        expect(page.locator("[data-neckline-variant]")).to_contain_text("左侧支撑与右侧压力")
        assert not periods
        # A fixed return-to-top control used to cover the right half of the toggle.
        toggle = page.locator("[data-flow-toggle]")
        expect(toggle).to_be_visible()
        assert toggle.evaluate("""button => {
            button.scrollIntoView({block: "end", behavior: "instant"});
            const box = button.getBoundingClientRect();
            return [box.left + 5, box.right - 5].every(x =>
                button.contains(document.elementFromPoint(x, box.top + box.height / 2)));
        }""")
        page.locator("[data-flow-jump]").click()
        expect(page.locator("[data-flow-results]")).to_contain_text("MU-USDT-SWAP")
        expect(page.locator("[data-flow-buckets]")).to_contain_text("价跌")
        expect(page.locator("[data-flow-mark]")).to_have_attribute("data-flow-mark", "3")
        prev = page.locator("[data-flow-prev]")
        following = page.locator("[data-flow-next]")
        expect(following).to_be_disabled()
        prev.click()
        expect(page.locator("[data-flow-confirmation]")).to_contain_text("价跌 · 差额为正")
        expect(prev).to_be_disabled()
        plot = page.locator("[data-flow-chart]")
        plot.press("Home")
        following.click()
        expect(page.locator("[data-flow-reading]")).to_contain_text("2026-09-07 04:00")
        page.locator("[data-flow-basis=estimated]").click()
        expect(page.locator("[data-flow-mark]")).to_have_count(0)
        expect(page.locator("[data-flow-confirmation]")).to_contain_text("小周期估算")
        expect(page.locator("[data-flow-reading]")).to_contain_text("2026-09-07 04:00")
        expect(prev).to_be_disabled()
        expect(following).to_be_disabled()
        page.locator("[data-flow-basis=reported]").click()
        drawer = page.locator("[data-flow-drawer]")
        expect(drawer).to_be_hidden()
        expect(page.locator(".order-flow table:visible")).to_have_count(0)
        page.locator("[data-flow-open=review]").click()
        expect(drawer).to_be_visible()
        page.locator("[data-flow-group=pattern]").click()
        expect(page.locator("[data-flow-buckets]")).to_contain_text("未见形态")
        page.locator(".of-events summary").click()
        page.locator("[data-flow-index]").click()
        expect(page.locator("[data-flow-reading]")).to_contain_text("2026-09-07 04:00")
        expect(drawer).to_be_hidden()
        expect(plot).to_be_focused()
        page.locator("[data-flow-open=review]").click()
        page.locator("[data-flow-phase=forward]").click()
        expect(page.locator("[data-flow-study]")).to_contain_text("暂无已收盘")
        page.locator("[data-flow-phase=holdout]").click()
        expect(page.locator("[data-flow-group=pattern]")).to_have_attribute("aria-pressed", "true")
        assert periods == ["4h"]
        page.locator("[data-flow-review-basis=cvd]").click()
        expect(page.locator("[data-flow-basis=cvd]")).to_have_attribute("aria-pressed", "true")
        page.locator("[data-flow-panel=detail]").click()
        expect(page.locator("[data-flow-stats]")).to_contain_text("摆动点")
        page.locator(".of-history summary").click()
        expect(page.locator(".of-history tbody tr")).to_have_count(5)
        capture_workbench(page, "price-flow-band")
        page.keyboard.press("Escape")
        expect(page.locator("[data-flow-open=review]")).to_be_focused()
        page.locator('[data-flow-period="1d"]').click()
        expect(page.locator("[data-flow-state]")).to_contain_text("来源待核验")
        expect(page.locator("[data-flow-chart]")).to_have_count(0)
        expect(page.locator("[data-neckline-band] rect")).to_have_count(2)
        assert periods == ["4h", "1d"]
        page.locator('[data-flow-period="4h"]').click()
        expect(page.locator("[data-flow-state]")).to_contain_text("暂时没有可展示的订单流")
        expect(page.locator("[data-flow-chart]")).to_have_count(0)
        expect(page.locator("[data-flow-results]")).to_have_attribute("aria-busy", "false")
        page.locator("[data-flow-toggle]").click()
        assert not errors
        browser.close()


@pytest.mark.parametrize("outcome", ["completed", "error"])
def test_missing_daily_band_backfills_after_paint_and_keeps_the_chart_on_error(outcome):
    payload = structure_payload()
    snapshot = payload["snapshot"]
    snapshot.update(timeframe="1d", instrument_id="xmu-usdt")
    observation = {
        "pattern_type": "double_top",
        "stage": "retested",
        "variant": "left_higher",
        "anchors": [
            {"time": payload["candles"][i]["ts_open"], "price": price, "role": role}
            for i, price, role in [
                (166, "121", "first_extreme"),
                (188, "114", "neckline"),
                (217, "119", "second_extreme"),
            ]
        ],
        "confirmation_time": "2026-08-10T10:00:00Z",
        "neckline_band": {"low": "114", "high": "117"},
        "refinement": {"timeframe": "4h", "status": "unchanged", "reason": "no_closed_bars"},
    }
    snapshot["classic_patterns"].update(reversals=[], reversal_observations=[observation])
    tasks = []

    def hint(route):
        body = route.request.post_data_json
        tasks.append((body["current_page"], body["timeframe"], body["reason"]))
        route.fulfill(json={"queued_keys": [body["current_page"]]})

    def task(route):
        if "structure" in route.request.url:
            snapshot["snapshot_version"] = "fixture-after-child"
            observation["refinement"] = {
                "timeframe": "4h",
                "status": "refined",
                "low": "115",
                "high": "116",
                "left": {"role": "support"},
                "right": {"role": "resistance"},
            }
        route.fulfill(json={"status": outcome})

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/api/v1/structure/tab/bundle?*", lambda route: route.fulfill(json=payload))
        page.route("**/api/v1/precompute/hint", hint)
        page.route("**/api/v1/precompute/tasks/**", task)
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=1d").status == 200
        )
        expect(page.locator("[data-neckline-variant]")).to_contain_text("颈线外带")
        expect(page.locator("#page-root")).to_have_attribute("data-structure-fetch-state", "idle")
        expected = [("analysis", "4h", "neckline_history")]
        if outcome == "completed":
            expected.append(("structure", "1d", "neckline_history"))
            expect(page.locator("[data-neckline-variant]")).to_contain_text("4h 内带")
        else:
            expect(page.locator("[data-neckline-variant]")).to_contain_text("4h 同源历史不足")
        assert tasks == expected
        expect(page.locator("[data-neckline-band] rect")).to_have_count(len(expected))
        assert not errors
        browser.close()


def test_week_preview_keeps_selected_closed_history_and_cancels_on_collapse():
    from app.services.order_flow import calculate_order_flow

    payload = structure_payload()
    payload["snapshot"].update(timeframe="1w", instrument_id="xmu-usdt")
    data = sample([100, 102])
    data.candles = [candle(BASE, 100, "1w"), candle(BASE + 168 * HOUR, 102, "1w", opening=101)]
    amount = next(iter(data.quote_volumes.values()))
    data.quote_volumes = {int(b.ts_open.timestamp()) * 1000: amount for b in data.candles}
    data.takers = dict.fromkeys(data.quote_volumes, next(iter(data.takers.values())))
    start = BASE + 336 * HOUR
    data.preview = sample([104], start=start)
    report = calculate_order_flow(data, "xmu-usdt", "1w", start + HOUR).model_dump(mode="json")
    assert report["preview"]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.clock.install(time=start + HOUR)
        page.route("**/api/v1/structure/tab/bundle?*", lambda route: route.fulfill(json=payload))
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=1w").status == 200
        )
        page.evaluate(
            """snap=>{
          const original=window.fetch;
          window.fetch=(url,opts)=>{
            if(!String(url).includes('/analysis/order-flow?')) return original(url,opts);
            if(!String(url).includes('stream=true')) throw Error('expected stream');
            window.flowSignal=opts.signal;
            return Promise.resolve(new Response(new ReadableStream({start(controller){
              const encoder=new TextEncoder();
              const push=(complete,snapshot)=>controller.enqueue(
                encoder.encode(JSON.stringify({complete,snapshot})+String.fromCharCode(10)));
              push(false,{...snap,preview:null});
              window.finishFlow=mode=>{
                if(mode!=='drop') push(true,{...snap,status:mode});
                controller.close();
              };
            }}),{headers:{'content-type':'application/x-ndjson'}}));
          };
        }""",
            report,
        )
        page.locator("[data-flow-jump]").click()
        state = page.locator("[data-flow-state]")
        expect(state).to_have_attribute("data-flow-state", "preview")
        plot = page.locator("[data-flow-chart]")
        expect(page.locator("[data-flow-preview]")).to_have_count(0)
        expect(page.locator("[data-flow-week]")).to_contain_text("正在核对")
        page.locator("[data-flow-basis=cvd]").click()
        plot.press("Home")
        page.locator("[data-flow-open=detail]").click()
        page.locator(".of-history summary").click()
        plot.evaluate("el=>window.firstChart=el")
        page.evaluate("finishFlow('ready')")
        expect(page.locator("[data-flow-preview]")).to_contain_text("2026-09-21 01:00")
        expect(page.locator("[data-flow-reading]")).to_contain_text("2026-09-14 00:00")
        assert plot.evaluate("el=>window.firstChart===el")
        expect(page.locator(".of-history[open]")).to_have_count(1)
        expect(page.locator("[data-flow-basis=cvd]")).to_have_attribute("aria-pressed", "true")
        capture_workbench(page, "weekly-preview")
        page.locator("[data-flow-close]").click()
        toggle = page.locator("[data-flow-toggle]")
        for outcome in ("drop", "stale", "collapse"):
            toggle.click()
            toggle.click()
            expect(state).to_have_attribute("data-flow-state", "preview")
            if outcome == "collapse":
                toggle.click()
                assert page.evaluate("window.flowSignal.aborted")
                break
            page.evaluate("mode=>finishFlow(mode)", outcome)
            expect(state).to_have_attribute(
                "data-flow-state", "ready" if outcome == "drop" else "unavailable"
            )
            expect(plot).to_have_count(1 if outcome == "drop" else 0)
            expect(page.locator("[data-flow-preview]")).to_have_count(0)
        assert not errors
        browser.close()


def test_cold_amd_primary_is_interactive_until_verified_supplement():
    from app.services.order_flow import calculate_order_flow

    payload = structure_payload()
    payload["snapshot"].update(timeframe="1h", instrument_id="xamd-usdt")
    data = sample([100, 102, 99, 97, 103])
    data.candles[-1] = candle(BASE + 4 * HOUR, 103, opening=97)
    data.symbol = "AMD-USDT-SWAP"
    for bar in data.candles:
        bar.instrument_id = data.symbol
    now = BASE + 5 * HOUR
    reports = [
        calculate_order_flow(data, "xamd-usdt", "1h", now, primary_only=early).model_dump(
            mode="json"
        )
        for early in (True, False)
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.clock.install(time=now)
        page.route("**/api/v1/structure/tab/bundle?*", lambda route: route.fulfill(json=payload))
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xamd-usdt&timeframe=1h").status
            == 200
        )
        page.evaluate(
            """([early,final])=>{
              const original=window.fetch;
              window.fetch=(url,opts)=>{
                if(!String(url).includes('/analysis/order-flow?')) return original(url,opts);
                if(!String(url).includes('timeframe=1h&stream=true')) throw Error('stream');
                window.flowSignal=opts.signal;
                return Promise.resolve(new Response(new ReadableStream({start(controller){
                  const push=frame=>controller.enqueue(
                    new TextEncoder().encode(JSON.stringify(frame)+String.fromCharCode(10)));
                  push({complete:false,primary_only:true,snapshot:early});
                  window.finishFlow=mode=>{
                    if(mode!=='drop') push({complete:true,primary_only:mode==='invalid',
                      snapshot:{...final,status:mode==='stale'?'stale':'ready'}});
                    controller.close();
                  };
                }}),{headers:{'content-type':'application/x-ndjson'}}));
              };
            }""",
            reports,
        )
        page.locator("[data-flow-jump]").click()
        state = page.locator("[data-flow-state]")
        expect(state).to_have_attribute("data-flow-state", "primary")
        plot = page.locator("[data-flow-chart]")
        expect(page.locator("[data-flow-reading]")).to_contain_text("核对中")
        expect(page.locator("[data-flow-pattern]")).to_contain_text("正在核对")
        expect(page.locator("[data-flow-study]")).to_have_count(0)
        page.locator("[data-flow-basis=estimated]").click()
        expect(page.locator("[data-flow-stats]")).to_contain_text("正在核对")
        plot.press("Home")
        plot.evaluate("el=>window.oldPrice=el.querySelector('svg')")
        page.evaluate("finishFlow('ready')")
        expect(state).to_have_attribute("data-flow-state", "ready")
        expect(plot).to_be_focused()
        assert plot.evaluate("el=>!!window.oldPrice && window.oldPrice===el.querySelector('svg')")
        expect(page.locator("[data-flow-basis=estimated]")).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator("[data-flow-reading]")).to_contain_text("2026-09-07 01:00")
        expect(page.locator("[data-flow-stats]")).not_to_contain_text("正在核对")
        expect(page.locator("[data-flow-study]")).to_have_count(1)
        page.locator("[data-flow-open=detail]").click()
        page.locator(".of-history summary").click()
        capture_workbench(page, "amd-primary")
        page.mouse.click(30, 500)
        expect(page.locator("[data-flow-drawer]")).to_be_hidden()
        toggle = page.locator("[data-flow-toggle]")
        for outcome in ("drop", "invalid", "stale", "collapse"):
            toggle.click()
            toggle.click()
            expect(state).to_have_attribute("data-flow-state", "primary")
            if outcome == "collapse":
                toggle.click()
                assert page.evaluate("window.flowSignal.aborted")
                break
            page.evaluate("mode=>finishFlow(mode)", outcome)
            expect(state).to_have_attribute("data-flow-state", "unavailable")
            expect(plot).to_have_count(0)
        assert not errors
        browser.close()


def test_cvd_drawer_orders_published_strength_and_jumps_to_confirmation():
    from decimal import Decimal

    from app.services.order_flow import calculate_order_flow

    payload = structure_payload()
    payload["snapshot"].update(timeframe="1h", instrument_id="xmu-usdt")
    source = sample([10, 11, 15, 12, 11, 10, 12, 16, 12, 11, 10, 12, 17, 13, 12, 10])
    source.takers = {
        k: (Decimal(30), Decimal(70)) if i <= 7 else (Decimal(45), Decimal(55))
        for i, k in enumerate(source.takers)
    }
    reports = [
        calculate_order_flow(
            source, "xmu-usdt", "1h", BASE + 16 * HOUR, primary_only=early
        ).model_dump(mode="json")
        for early in (True, False)
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("**/api/v1/structure/tab/bundle?*", lambda route: route.fulfill(json=payload))
        assert (
            page.goto(BASE_URL + "/stocks/structure?instrument=xmu-usdt&timeframe=1h").status == 200
        )
        page.evaluate(
            """([early, final]) => {
              const original = window.fetch;
              window.fetch = (url, opts) => {
                if (!String(url).includes('/analysis/order-flow?')) return original(url, opts);
                return Promise.resolve(new Response(new ReadableStream({start(controller){
                  const push = frame => controller.enqueue(
                    new TextEncoder().encode(JSON.stringify(frame)+String.fromCharCode(10)));
                  push({complete:false, primary_only:true, snapshot:early});
                  window.finishFlow = () => {
                    push({complete:true, primary_only:false, snapshot:final});
                    controller.close();
                  };
                }}), {headers:{'content-type':'application/x-ndjson'}}));
              };
            }""",
            reports,
        )
        page.locator("[data-flow-jump]").click()
        page.locator("[data-flow-open=cvd]").click()
        drawer = page.locator("[data-flow-drawer]")
        expect(drawer).to_be_visible()
        records = drawer.locator(".of-record")
        expect(records).to_have_count(2)
        expect(records.first).to_contain_text("15:00 UTC 确认")
        expect(records.first).to_contain_text("差额强度 —")
        expect(drawer.locator("[data-flow-sort]")).to_be_hidden()
        page.evaluate("finishFlow()")
        expect(records.first).to_contain_text("差额强度 10%")
        expect(drawer).to_be_visible()
        drawer.locator("[data-flow-order=strength]").click()
        expect(records.first).to_contain_text("差额强度 40%")
        expect(records.first).to_contain_text("10:00 UTC 确认")
        expect(records.last).to_contain_text("15:00 UTC 确认")
        capture_workbench(page, "cvd-strength")
        records.first.locator("[data-flow-cvd-index]").click()
        expect(drawer).to_be_hidden()
        expect(page.locator("[data-flow-chart]")).to_be_focused()
        expect(page.locator("[data-flow-confirmation]")).to_contain_text("常规顶背离")
        expect(page.locator("[data-flow-reading]")).to_contain_text("2026-09-07 10:00")
        expect(page.locator(".of-summary")).to_contain_text("15:00 UTC")
        page.locator("[data-flow-open=cvd]").click()
        drawer.locator("[data-flow-order=recent]").click()
        expect(records.first).to_contain_text("15:00 UTC 确认")
        page.keyboard.press("Escape")
        expect(page.locator("[data-flow-open=cvd]")).to_be_focused()
        assert not errors
        browser.close()
