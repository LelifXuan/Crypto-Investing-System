"""Browser plugin not available; Playwright verifies the archived worker graph."""

import pytest
from playwright.sync_api import sync_playwright
from test_research_macro_capture import macro_request, macro_rules
from test_research_publication import publisher as publisher
from test_workbench_browser_contract import BASE_URL


@pytest.fixture
async def macro_blob(publisher):
    request = await macro_request(publisher)
    return {
        "rules": macro_rules().model_dump(mode="json"),
        "state": request.inputs,
        "expected": request.output,
    }


def test_v21_worker_replays_eighteen_modules_without_current_market_requests(macro_blob):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2560, "height": 1440})
        errors, requests = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on(
            "request",
            lambda request: requests.append(request.url) if "/api/v1/" in request.url else None,
        )
        response = page.goto(f"{BASE_URL}/health/ready")
        assert response.status == 200
        result = page.evaluate(
            """async ({rules,state})=>{
          let active=0;const urls=new Set(),WorkerOriginal=window.Worker;
          window.Worker=class extends WorkerOriginal{
            constructor(...args){super(...args);active++;this.live=true;}
            terminate(){if(this.live){active--;this.live=false;}return super.terminate();}};
          const create=URL.createObjectURL.bind(URL),revoke=URL.revokeObjectURL.bind(URL);
          URL.createObjectURL=blob=>{const value=create(blob);urls.add(value);return value;};
          URL.revokeObjectURL=value=>{urls.delete(value);return revoke(value);};
          const {replayReading,canonical}=await import('/static/pages/research/reading_replay.js');
          const output=await replayReading(rules,state);
          const abort=new AbortController();abort.abort();let stopped=false;
          try{await replayReading(rules,state,{signal:abort.signal});}
          catch(error){stopped=error.name==='AbortError';}
          // Match capture/replay wire semantics: undefined object properties
          // are omitted, not converted to null by Playwright's transport.
          return {output:JSON.parse(canonical(output)),active,urls:urls.size,stopped};
        }""",
            macro_blob,
        )
        assert result["output"] == macro_blob["expected"]
        assert result["stopped"] and result["active"] == result["urls"] == 0
        assert not requests and not errors
        browser.close()
