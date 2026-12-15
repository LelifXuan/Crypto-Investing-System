"""Browser plugin unavailable; actual module Workers, no application API reads."""

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from test_research_divergence_evolution_capture import js, version_rules
from test_research_fomc import registered as registered
from test_research_fomc_capture import candidate, framed_state
from test_research_publication import publisher as publisher


@pytest.fixture(params=["crypto-price-v2", "crypto-price-v3"])
async def fomc_worker_records(publisher, registered, request):
    state = await candidate(publisher, registered, formula=request.param)
    old = {k: v for k, v in state.items() if k not in {"fomcContext", "fomcContextError"}}
    return [
        dict(
            rules=version_rules("research-reading-v26").model_dump(mode="json"),
            inputs=old,
            output=js(old, module="reading_v26.js"),
        ),
        *(
            dict(
                rules=version_rules("research-reading-v27").model_dump(mode="json"),
                inputs=value,
                output=js(state, module="reading_v27.js"),
            )
            for value in (state, framed_state(state["fomcContext"], source=state))
        ),
        dict(
            rules=version_rules("research-reading-v28").model_dump(mode="json"),
            inputs=state,
            output=js(state, module="reading_v28.js"),
        ),
    ]


def test_v27_plain_framed_and_legacy_worker_outputs_cancel_and_reclaim(
    fomc_worker_records,
):
    source = (
        Path(__file__).resolve().parents[1] / "app/static/pages/research/reading_replay.js"
    ).read_text(encoding="utf-8")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            errors, console, requests = [], [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "console",
                lambda message: console.append(message.text) if message.type == "error" else None,
            )
            # Blob module Workers need a non-opaque document origin. Fulfil the
            # component harness locally; it has no current market endpoints.
            page.route(
                "http://localhost/fomc-replay-test",
                lambda route: route.fulfill(
                    content_type="text/html",
                    body="<title>Archived policy replay</title>",
                ),
            )
            page.goto("http://localhost/fomc-replay-test")
            page.on(
                "request",
                lambda request: (
                    requests.append(request.url) if request.url.startswith("http") else None
                ),
            )
            result = page.evaluate(
                """async ({source,records}) => {
              const urls=new Set(),workers=new Set();let created=0,terminated=0;
              const create=URL.createObjectURL.bind(URL),revoke=URL.revokeObjectURL.bind(URL);
              const Base=Worker;
              URL.createObjectURL=value=>{const url=create(value);urls.add(url);return url};
              URL.revokeObjectURL=value=>{urls.delete(value);revoke(value)};
              window.Worker=class extends Base {
                constructor(...args){super(...args);workers.add(this);created++}
                terminate(){workers.delete(this);terminated++;return super.terminate()}
              };
              const loader=URL.createObjectURL(new Blob([source],{type:'text/javascript'}));
              const {replayReading,canonical}=await import(loader);URL.revokeObjectURL(loader);
              const outputs=[];let reclaimed=true;
              for(const record of records)for(let i=0;i<2;i++) {
                const value=await replayReading(record.rules,record.inputs);
                outputs.push(canonical(value)===canonical(record.output));
                reclaimed&&=workers.size===0&&urls.size===0;
              }
              const first=records[1];let rejected=0;
              const fail=async operation=>{try{await operation;throw Error('Unexpected success')}
                catch(error){if(error.message==='Unexpected success')throw error;rejected++}
                reclaimed&&=workers.size===0&&urls.size===0;};
              const early=new AbortController();early.abort();
              await fail(replayReading(first.rules,first.inputs,{signal:early.signal}));
              const live=new AbortController();
              const pending=replayReading(first.rules,first.inputs,{signal:live.signal});
              live.abort();await fail(pending);
              const wrong=structuredClone(first.rules);delete wrong.files['reading_v27.js'];
              await fail(replayReading(wrong,first.inputs));
              const broken=structuredClone(first.rules);
              broken.files['fomc_history.js']='not valid JavaScript';
              await fail(replayReading(broken,first.inputs));
              const input=structuredClone(records[2].inputs);input.capturePool.payload.chunks=['!'];
              await fail(replayReading(first.rules,input));
              return {outputs,rejected,reclaimed,allTerminated:created===terminated};
            }""",
                dict(source=source, records=fomc_worker_records),
            )
            assert result == dict(
                outputs=[True] * 8, rejected=5, reclaimed=True, allTerminated=True
            )
            assert errors == console == requests == []
        finally:
            browser.close()
