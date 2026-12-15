"""Exercise actual panel interactions while the server still owes sources."""

from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright
from test_equity_flow import parse, raw
from test_structure_workbench import structure_payload
from test_workbench_browser_contract import BASE_URL, capture_workbench

from app.schemas.equity_flow import EquityFlowRead, SourceState
from app.services.equity_flow import summarize


def frame(*feeds, complete=False, ticker="MU", older=False):
    days = (4, 7, 8, 9, 10, 11) if not older else (3, 4, 7, 8, 9, 10)
    rows = parse(*(raw(f"2026-12-{d:02d}") for d in days))
    day = rows[-1].day
    values = {
        "coinglass": rows,
        "prices": [dict(day=day, low="10", high="13", open="11", close="12", volume=50)],
        "short_volume": [dict(day=day, short="12", total="50")],
        "short_interest": [dict(day=day, short="120")],
    }
    snapshot = EquityFlowRead(
        instrument_id=f"x{ticker.lower()}-usdt",
        symbol=ticker,
        status="partial",
        sources=[
            SourceState(
                source=k,
                count=len(values[k]),
                through=day,
                status="ready",
                message="已核验",
                fetched_at="2026-12-11T23:00:00Z",
            )
            for k in feeds
        ],
        windows=[summarize(rows)] if "coinglass" in feeds else [],
        **{("flows" if k == "coinglass" else k): values[k] for k in feeds},
    )
    return {"snapshot": snapshot.model_dump(mode="json"), "complete": complete}


def open_panel(page):
    def respond(route):
        iid = parse_qs(urlsplit(route.request.url).query)["instrument_id"][0]
        bundle = structure_payload()
        bundle["snapshot"].update(instrument_id=iid, timeframe="4h")
        route.fulfill(json=bundle)

    page.route("**/api/v1/structure/tab/bundle?*", respond)
    # Route.fulfill buffers the full body. Control individual chunks to test
    # the period between arrivals, including UTF-8 split across two chunks.
    page.add_init_script(r"""
        const original = window.fetch;
        window.reads = [];
        window.fetch = async (url, init) => {
          const u = new URL(url, location.href);
          if (u.pathname !== "/api/v1/analysis/equity-flows") return original(url,init);
          const read={signal:init.signal, params:Object.fromEntries(u.searchParams)};
          reads.push(read);
          const stream = new ReadableStream({
            start(controller){
              read.send = (...frames) => {
                const text=frames.map(f=>JSON.stringify(f)+"\n").join("");
                const bytes=new TextEncoder().encode(text);
                const split=bytes.findIndex(b=>b>127)+1;
                controller.enqueue(bytes.slice(0,split));
                controller.enqueue(bytes.slice(split));
                if(frames.at(-1).complete) controller.close();
              };
              read.close=()=>controller.close();
              init.signal.addEventListener("abort",()=>controller.error(init.signal.reason));
            }
          });
          return new Response(stream,{headers:{"Content-Type":"application/x-ndjson"}});
        };
    """)
    assert page.goto(f"{BASE_URL}/stocks/structure?instrument=xmu-usdt&timeframe=4h").status == 200
    page.locator("[data-equity-jump]").click()
    page.wait_for_function("reads.length === 1")
    assert page.evaluate("reads[0].params") == {"instrument_id": "xmu-usdt", "stream": "true"}


def test_truncated_read_retracts_open_history_and_finra_has_its_own_source():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        open_panel(page)
        page.evaluate("f=>reads[0].send(f)", frame("coinglass"))
        page.locator("[data-eq-open=history]").click()
        drawer = page.locator("dialog[data-eq-drawer]")
        expect(drawer.locator("[data-eq-day]")).to_have_count(6)
        drawer.locator("[data-eq-day]").first.focus()
        page.evaluate("reads[0].close()")
        expect(page.locator("[data-eq-status]")).to_contain_text("暂不可用")
        expect(page.locator("[data-eq-chart=flow]")).to_have_count(0)
        expect(drawer).to_be_hidden(timeout=1500)
        expect(drawer.locator("[data-eq-day]")).to_have_count(0)
        expect(page.locator("[data-eq-close]")).to_be_focused()
        page.locator("[data-eq-refresh]").click()
        page.wait_for_function("reads.length === 2")
        page.evaluate("f=>reads[1].send(f)", frame("short_volume", complete=True))
        expect(page.locator("[data-eq-chart=volume]")).to_be_visible()
        expect(page.locator("[data-eq-open=history]")).to_have_count(0)
        page.locator("[data-eq-open=sources]").click()
        expect(drawer.locator("tbody")).to_contain_text("FINRA 卖空成交")
        expect(drawer.locator("tbody")).to_contain_text("2026-12-11 23:00")
        expect(drawer.locator("tbody")).not_to_contain_text("CoinGlass")
        browser.close()


def test_open_history_keeps_day_focus_and_scroll_when_price_supplements_arrive():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        open_panel(page)
        page.evaluate("f=>reads[0].send(f)", frame("coinglass"))
        history = page.locator("[data-eq-open=history]")
        history.click()
        # Exercise both scroll axes without loading a long historical fixture.
        page.add_style_tag(
            content="""
            .eq-panel .eq-drawer-body {max-height: 180px}
            .eq-panel .eq-drawer table {min-width: 2100px}
        """
        )
        drawer = page.locator("dialog[data-eq-drawer]")
        day = drawer.locator("[data-eq-day='2026-12-09']")
        day.focus()
        body = drawer.locator(".eq-drawer-body")
        grid = drawer.locator(".eq-scroll")
        body.evaluate("el=>el.scrollTop=70")
        grid.evaluate("el=>el.scrollLeft=50")
        page.evaluate("f=>reads[0].send(f)", frame("coinglass", "prices", complete=True))
        expect(page.locator("[data-eq-body]")).to_have_attribute("aria-busy", "false")
        expect(day).to_be_focused(timeout=1500)
        assert body.evaluate("el=>el.scrollTop") == 70
        assert grid.evaluate("el=>el.scrollLeft") == 50
        page.keyboard.press("Escape")
        expect(history).to_be_focused()
        history.click()
        day.click()
        expect(page.locator("[data-eq-chart=flow]")).to_contain_text("2026-12-09")
        browser.close()


def test_flow_arrives_first_and_remains_interactive_while_independent_sources_land():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_panel(page)
        body = page.locator("[data-eq-body]")
        flow = body.locator("[data-eq-chart=flow]")
        volume = body.locator("[data-eq-chart=volume]")
        page.evaluate("f=>reads[0].send(f)", frame("coinglass"))
        expect(flow).to_be_visible()
        expect(body).to_have_attribute("aria-busy", "true")
        expect(volume).to_have_count(0)
        expect(body.locator(".eq-feeds .eq-wait")).to_be_visible()
        expect(page.locator("[data-eq-status]")).to_be_empty()
        # A sticky filter previously covered the title and refresh controls.
        page.locator("#equity-flows").evaluate(
            "e=>e.scrollIntoView({block:'start',behavior:'instant'})"
        )
        assert page.evaluate("""() =>
            document.querySelector('.eq-panel h3').getBoundingClientRect().top >
            document.querySelector('.structure-toolbar-card').getBoundingClientRect().bottom
        """)
        expect(body.locator(".eq-window [data-eq-window]")).to_have_count(1)
        expect(body.locator(".eq-window")).to_contain_text("近 6 条")
        page.locator("[data-eq-size=large]").click()
        page.locator("[data-eq-range='5']").click()
        flow.press("Home")
        flow.evaluate("e=>{window.initialFlow=e}")
        capture_workbench(page, "equity-first-current")
        page.evaluate("f=>reads[0].send(f)", frame("coinglass", "short_volume"))
        expect(volume).to_be_visible()
        expect(volume.locator(".eq-price")).to_have_count(0)
        assert flow.evaluate("e=>e===window.initialFlow")
        expect(flow).to_be_focused()
        feeds = ("coinglass", "short_volume", "prices")
        page.evaluate(
            "frames=>reads[0].send(...frames)",
            [frame(*feeds), frame(*feeds, "short_interest", complete=True)],
        )
        expect(body).to_have_attribute("aria-busy", "false")
        expect(body.locator("[data-eq-chart]")).to_have_count(3)
        expect(body.locator(".eq-wait")).to_have_count(0)
        expect(volume.locator(".eq-price").first).to_be_visible()
        expect(flow).to_be_focused()
        expect(flow.locator("rect")).to_have_count(5)
        expect(flow).to_contain_text("大单净额")
        expect(flow).to_contain_text("2026-12-07")
        page.locator('[data-eq-open="history"]').click()
        expect(page.locator("dialog[data-eq-drawer] table")).to_be_visible()
        page.locator("[data-eq-drawer-close]").click()
        capture_workbench(page, "equity-stream-complete")

        page.locator("[data-eq-refresh]").click()
        page.wait_for_function("reads.length === 2")
        assert page.evaluate("reads[1].params.force") == "true"
        page.evaluate("f=>reads[1].send(f)", frame("short_volume"))
        expect(volume).to_be_visible()
        expect(flow).to_have_count(0)
        page.evaluate("f=>reads[1].send(f)", frame(*feeds, complete=True))
        expect(flow).to_contain_text("2026-12-07")
        expect(flow.locator("rect")).to_have_count(5)
        page.locator('[data-eq-open="history"]').click()
        expect(page.locator("dialog[data-eq-drawer] table")).to_be_visible()
        page.locator("[data-eq-drawer-close]").click()
        assert not errors
        browser.close()


def test_switch_aborts_stream_and_truncated_or_mismatched_reads_are_never_complete():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        open_panel(page)
        plot = page.locator("[data-eq-chart=flow]")
        page.evaluate("f=>reads[0].send(f)", frame("coinglass"))
        expect(plot).to_be_visible()
        page.locator('[data-dropdown-id="structure-instrument"]').click()
        page.get_by_role("option").filter(has_text="AMD").first.click()
        page.wait_for_function("reads.length===2 && reads[0].signal.aborted")
        expect(plot).to_have_count(0)
        expect(page.locator(".eq-panel h3")).to_contain_text("AMD")
        page.evaluate("f=>reads[1].send(f)", frame("coinglass", complete=True))
        status = page.locator("[data-eq-status]")
        expect(status).to_contain_text("暂不可用")
        expect(plot).to_have_count(0)
        page.locator("[data-eq-refresh]").click()
        page.wait_for_function("reads.length===3")
        page.evaluate("f=>reads[2].send(f)", frame("coinglass", ticker="AMD"))
        expect(plot).to_be_visible()
        page.evaluate("reads[2].close()")
        expect(status).to_contain_text("暂不可用")
        expect(plot).to_have_count(0)
        page.locator("[data-eq-refresh]").click()
        page.wait_for_function("reads.length===4")
        page.evaluate("f=>reads[3].send(f)", frame("short_volume", ticker="AMD"))
        expect(page.locator("[data-eq-chart=volume]")).to_be_visible()
        page.evaluate(
            "f=>reads[3].send(f)",
            frame("coinglass", "short_volume", complete=True, ticker="AMD", older=True),
        )
        expect(status).to_contain_text("暂不可用")
        expect(plot).to_have_count(0)
        page.locator("[data-eq-refresh]").click()
        page.wait_for_function("reads.length===5")
        page.locator("[data-eq-close]").click()
        page.wait_for_function("reads[4].signal.aborted")
        expect(page.locator("#equity-flows")).to_be_hidden()
        assert not errors
        browser.close()
