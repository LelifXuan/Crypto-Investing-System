"""The latest-only session panel must never expose another instrument or leak into replay."""

import pytest
from playwright.sync_api import expect, sync_playwright
from test_equity_progress_browser import frame, open_panel
from test_equity_sessions import FRIDAY, HOUR, IID, hours, stocks
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import BASE_URL

from app.schemas.equity_flow import EquityFlowRead, SessionGapRead
from app.services.equity_sessions import session_gaps


def session_report(with_prices=True):
    end = FRIDAY + 75 * HOUR
    return SessionGapRead(
        instrument_id=IID,
        symbol="MU",
        status="ready",
        as_of=end,
        token_through=end,
        prices_through=end.date() if with_prices else None,
        rows=session_gaps(IID, hours(FRIDAY, 75), stocks() if with_prices else [], end),
    ).model_dump(mode="json")


def test_sessions_lazy_load_validate_recover_filter_and_stop():
    payload = structure_payload()
    payload["snapshot"].update(timeframe="1h", instrument_id=IID)
    report = session_report()
    warming = dict(report, status="warming", rows=[], refresh_task_key=f"analysis:{IID}:1h:720")
    empty = EquityFlowRead(
        instrument_id=IID, symbol="MU", status="unavailable", sources=[]
    ).model_dump(mode="json")
    calls = []
    tasks = []
    errors = []

    def sessions(route):
        calls.append(route.request.url)
        responses = [
            dict(report, symbol="AMD"),
            dict(report, token_through=FRIDAY.isoformat()),
            warming,
            warming,
            report,
            warming,
        ]
        route.fulfill(json=responses[len(calls) - 1])

    def task(route):
        tasks.append(route.request.url)
        route.fulfill(json={"status": "completed" if len(tasks) <= 2 else "running"})

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/api/v1/structure/tab/bundle?*", lambda r: r.fulfill(json=payload))
        page.route("**/api/v1/analysis/equity-flows?*", lambda r: r.fulfill(json=empty))
        page.route("**/api/v1/analysis/equity-flows/sessions?*", sessions)
        page.route("**/api/v1/precompute/tasks/**", task)
        assert (
            page.goto(BASE_URL + f"/stocks/structure?instrument={IID}&timeframe=1h").status == 200
        )
        expect(page.locator(".structure-chart-svg .structure-candle").first).to_be_visible()
        page.locator("[data-equity-jump]").click()
        toggle = page.locator("[data-session-toggle]")
        expect(toggle).to_be_visible()
        assert not calls
        toggle.click()
        retry = page.locator("[data-session-retry]")
        rows = page.locator("[data-session-day]")
        expect(retry).to_be_visible()
        expect(rows).to_have_count(0)
        with page.expect_response("**/analysis/equity-flows/sessions?*"):
            retry.click()
        expect(retry).to_be_visible()
        expect(rows).to_have_count(0)
        retry.click()
        expect(rows).to_have_count(2)
        page.locator("[data-gap-filter=weekend]").click()
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text("-2%")
        expect(rows.locator("svg")).to_have_count(1)
        assert len(calls) == 5 and len(tasks) == 2
        toggle.click()
        expect(rows).to_have_count(0)
        with page.expect_response("**/api/v1/precompute/tasks/**"):
            toggle.click()
        toggle.click()
        page.wait_for_timeout(1200)
        assert len(tasks) == 3
        page.locator(".eq-replay summary").click()
        page.locator(".eq-replay input").fill("2026-12-12T00:00")
        page.locator(".eq-replay button").click()
        expect(page.locator("[data-eq-latest]")).to_be_visible()
        expect(toggle).to_have_count(0)
        assert len(calls) == 6 and not errors
        browser.close()


@pytest.mark.parametrize("read_hour", [True, False])
def test_pending_stock_stream_preserves_weekend_filter_and_rejects_mixed_bars(read_hour):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(r"""
            (() => {
              const original=window.fetch;
              window.gaps=[];
              window.fetch=async (url,init)=>{
                const u=new URL(url,location.href);
                if (u.pathname!=="/api/v1/analysis/equity-flows/sessions") {
                  return original(url,init);
                }
                const item={signal:init.signal,params:Object.fromEntries(u.searchParams)};
                gaps.push(item);
                return new Response(new ReadableStream({start(c){
                  item.send=(snapshot,complete=false)=>{
                    c.enqueue(new TextEncoder().encode(JSON.stringify({snapshot,complete})+"\n"));
                    if(complete)c.close();
                  };
                  init.signal.addEventListener("abort",()=>c.error(init.signal.reason));
                }}),{headers:{"Content-Type":"application/x-ndjson"}});
              };
            })();
        """)
        open_panel(page)
        page.evaluate("f=>reads[0].send(f)", frame("coinglass", complete=True))
        toggle = page.locator("[data-session-toggle]")
        toggle.click()
        page.wait_for_function("gaps.length===1")
        assert page.evaluate("gaps[0].params") == {"instrument_id": IID, "stream": "true"}
        host = page.locator("[data-eq-sessions]")
        rows = host.locator("[data-session-day]")
        source = host.locator("[data-session-source]")
        weekend = host.locator("[data-gap-filter=weekend]")
        preview = session_report(False)
        final = session_report()
        page.evaluate("f=>gaps[0].send(f)", preview)
        expect(rows).to_have_count(2)
        expect(host).to_have_attribute("aria-busy", "true")
        expect(source).to_contain_text("正在核对原股日线")
        expect(host.locator("[data-session-summary]")).not_to_contain_text("同向 0 段")
        weekend.click()
        expect(rows).to_have_count(1)
        expect(rows.locator("td").nth(5)).to_have_text("—")
        plot = rows.locator("[data-session-hour]")
        if read_hour:
            plot.press("Home")
            plot.press("ArrowRight")
            expect(host.locator("[data-session-reading]")).to_contain_text("2026-11-27 19:00 UTC")
        page.evaluate("window.sessionSvg=document.querySelector('[data-session-day] svg')")
        page.evaluate("f=>gaps[0].send(f,true)", final)
        expect(host).to_have_attribute("aria-busy", "false")
        expect(source).to_contain_text("ChartExchange")
        expect(rows.locator("td").nth(5)).to_have_text("-2%")
        assert page.evaluate("window.sessionSvg===document.querySelector('[data-session-day] svg')")
        if read_hour:
            expect(plot).to_be_focused()
            expect(plot).to_have_attribute("aria-valuenow", "1")
            expect(host.locator("[data-session-reading]")).to_contain_text("2026-11-27 19:00 UTC")
        else:
            expect(weekend).to_be_focused()
        expect(weekend).to_have_attribute("aria-pressed", "true")
        toggle.click()
        toggle.click()
        page.wait_for_function("gaps.length===2")
        page.evaluate("f=>gaps[1].send(f)", preview)
        expect(rows).to_have_count(1)
        mixed = session_report()
        mixed["rows"][0]["hourly_pct"][5] = "99"
        page.evaluate("f=>gaps[1].send(f,true)", mixed)
        expect(host.locator("[data-session-retry]")).to_be_visible()
        expect(rows).to_have_count(0)
        host.locator("[data-session-retry]").click()
        page.wait_for_function("gaps.length===3")
        page.evaluate("f=>gaps[2].send(f)", preview)
        expect(rows).to_have_count(1)
        page.locator("[data-eq-close]").click()
        page.wait_for_function("gaps[2].signal.aborted")
        expect(rows).to_have_count(0)
        assert not errors
        browser.close()


def test_session_error_retries_only_once_and_close_discards_timer():
    unavailable = dict(session_report(False), status="unavailable", rows=[], token_through=None)
    calls = []

    def serve(route):
        calls.append(route.request.url)
        route.fulfill(json=session_report() if len(calls) == 5 else unavailable)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        page.route("**/analysis/equity-flows/sessions?*", serve)
        open_panel(page)
        page.evaluate(
            "f=>reads[0].send(f)",
            frame("coinglass", "prices", "short_volume", "short_interest", complete=True),
        )
        toggle = page.locator("[data-session-toggle]")
        host = page.locator("[data-eq-sessions]")
        toggle.click()
        expect(host).to_contain_text("稍后自动重试")
        page.clock.fast_forward(122000)
        expect(host).to_contain_text("暂时无法核对")
        page.clock.fast_forward(123000)
        assert len(calls) == 2
        toggle.click()
        toggle.click()
        expect(host).to_contain_text("稍后自动重试")
        toggle.click()
        page.clock.fast_forward(122000)
        assert len(calls) == 3
        toggle.click()
        expect(host).to_contain_text("稍后自动重试")
        page.clock.fast_forward(122000)
        expect(host.locator("[data-session-day]")).to_have_count(2)
        assert len(calls) == 5
        browser.close()


def test_cash_source_recovery_rechecks_open_token_table_without_manual_refresh():
    requests = []

    def serve(route):
        requests.append(route.request.url)
        route.fulfill(json=session_report(with_prices=len(requests) > 1))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        page.clock.install()
        page.route("**/analysis/equity-flows/sessions?*", serve)
        payload = structure_payload()
        payload["snapshot"].update(timeframe="1h", instrument_id=IID)
        page.route("**/api/v1/structure/tab/bundle?*", lambda r: r.fulfill(json=payload))

        def cash(route):
            feeds = (
                ("coinglass",) if "stream=true" in route.request.url else ("coinglass", "prices")
            )
            route.fulfill(json=frame(*feeds, complete=True)["snapshot"])

        page.route("**/api/v1/analysis/equity-flows?*", cash)
        page.goto(BASE_URL + f"/stocks/structure?instrument={IID}&timeframe=1h")
        page.locator("[data-equity-jump]").click()
        expect(page.locator("[data-eq-body]")).to_have_attribute("aria-busy", "false")
        page.locator("[data-session-toggle]").click()
        host = page.locator("[data-eq-sessions]")
        expect(host).to_contain_text("暂无可核验的原股日线")
        host.locator("[data-gap-filter=weekend]").click()
        page.clock.fast_forward(92000)
        expect(host.locator("[data-session-source]")).to_contain_text("ChartExchange")
        expect(host.locator("[data-session-day]")).to_have_count(1)
        expect(host.locator("[data-session-day] td").nth(5)).to_have_text("-2%")
        page.clock.fast_forward(122000)
        assert len(requests) == 2
        browser.close()
