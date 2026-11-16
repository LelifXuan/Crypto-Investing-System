"""Browser plugin not available; actual Chromium archived-worker regression.

This verifies both archived v23 and v24 module graphs independently of defaults.
"""

from copy import deepcopy

import pytest
from playwright.sync_api import sync_playwright
from test_research_divergence_evolution_capture import (
    js,
    staged_request,
    staged_rules,
    version_rules,
)
from test_research_publication import publisher as publisher
from test_research_readings import reading_output
from test_workbench_browser_contract import BASE_URL


@pytest.fixture
async def archived_evolution(publisher):
    request, _ = await staged_request(publisher)
    old_state = deepcopy(request.inputs)
    old_state.pop("divergenceEvolution")
    old_state.pop("divergenceEvolutionError")
    compact = deepcopy(request.inputs)
    compact["divergenceEvolution"].pop("current")
    compact["divergenceEvolution"]["schema_version"] = "research-divergence-evolution-attachment-v1"
    pooled = js(
        compact,
        function="compactCaptureInputs",
        module="evolution_context.js",
        argument="data,{minimumBytes:0}",
    )
    return [
        dict(
            rules=version_rules("research-reading-v23").model_dump(mode="json"),
            inputs=old_state,
            output=reading_output(old_state, reader="reading_v23.js"),
        ),
        dict(
            rules=staged_rules().model_dump(mode="json"),
            inputs=request.inputs,
            output=request.output,
        ),
        dict(
            rules=staged_rules().model_dump(mode="json"),
            inputs=compact,
            output=request.output,
        ),
        dict(
            rules=staged_rules().model_dump(mode="json"),
            inputs=pooled,
            output=request.output,
        ),
    ]


def test_actual_v23_v24_module_workers_replay_offline_and_reclaim_resources(archived_evolution):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 2560, "height": 1440})
            page.add_init_script("""window.openBlobs=new Set();window.activeWorkers=0;
                const create=URL.createObjectURL.bind(URL),revoke=URL.revokeObjectURL.bind(URL);
                URL.createObjectURL=(v)=>{const u=create(v);openBlobs.add(u);return u;};
                URL.revokeObjectURL=(u)=>{openBlobs.delete(u);revoke(u);};
                const WorkerBase=window.Worker;
                window.Worker=class extends WorkerBase{
                  constructor(...args){super(...args);this.live=true;activeWorkers++;}
                  terminate(){if(this.live){activeWorkers--;this.live=false;}
                    return super.terminate();}};
            """)
            errors, requests = [], []
            page.on("pageerror", lambda err: errors.append(str(err)))
            response = page.goto(f"{BASE_URL}/health/ready", wait_until="domcontentloaded")
            assert response.status == 200
            page.evaluate(
                "async()=>{window.archivedReplay="
                "await import('/static/pages/research/reading_replay.js');}"
            )
            page.on(
                "request",
                lambda request: (
                    requests.append(request.url) if request.url.startswith("http") else None
                ),
            )
            for record in archived_evolution:
                for _ in range(2):
                    result = page.evaluate(
                        """async record=>{
                      const output=await archivedReplay.replayReading(record.rules,record.inputs);
                      const same=archivedReplay.canonical(output)===
                        archivedReplay.canonical(record.output);
                      return {same,
                        version:output.version,workers:activeWorkers,blobs:openBlobs.size};
                    }""",
                        record,
                    )
                    assert result == dict(
                        same=True, version=record["rules"]["reader_version"], workers=0, blobs=0
                    )
            bad = deepcopy(archived_evolution[1])
            bad["rules"]["files"].pop("evolution_context.js")
            result = page.evaluate(
                """async record=>{
              let message='';try{await archivedReplay.replayReading(record.rules,record.inputs);}
              catch(e){message=e.message;}
              const c=new AbortController();c.abort();let aborted='';
              try{await archivedReplay.replayReading(record.rules,record.inputs,{signal:c.signal});}
              catch(e){aborted=e.name;}
              return {message,aborted,workers:activeWorkers,blobs:openBlobs.size};
            }""",
                bad,
            )
            assert result == dict(
                message="Archived rule graph invalid", aborted="AbortError", workers=0, blobs=0
            )
            assert requests == [] and errors == []
        finally:
            browser.close()
