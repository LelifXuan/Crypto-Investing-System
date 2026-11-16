"""UI bindings reject races, retain only same-root LKG, and separate trace failures."""

import json
import subprocess
from datetime import datetime, timedelta

import pytest
from test_research_participation import inputs
from test_research_participation_reader import legacy_capture
from test_research_participation_reading import candidate_request
from test_research_publication import publisher as publisher

from app.services.research_chart import build_research_chart
from app.services.research_participation_comparison_reader import (
    ResearchParticipationComparisonService,
)
from app.services.research_participation_reader import ResearchParticipationService
from app.services.research_reading_rules import RULE_ROOT


@pytest.fixture
async def participation_state(publisher):
    request, at, _ = await candidate_request(publisher)
    state = request.inputs
    roots = {p["series"]["timeframe"]: p["snapshot"] for p in state["data"]["prices"]}
    state["participationTrace"] = (
        await ResearchParticipationService(publisher, clock=lambda: at).read(
            asset=state["asset"],
            product=state["product"],
            as_of=at,
            four_hour_snapshot_id=roots["4h"]["snapshot_id"],
            day_snapshot_id=roots["1d"]["snapshot_id"],
            limit=480,
        )
    ).model_dump(mode="json")
    state["participationTraceError"] = False
    snap = await publisher.snapshot(roots["4h"]["snapshot_id"], as_of=at)
    state["chart"] = build_research_chart(snap, await publisher.history(snap), 120).model_dump(
        mode="json"
    )
    return state


@pytest.fixture
async def gapped_participation_state(participation_state, publisher):
    state = participation_state
    _, _, _, _, bodies = inputs(count=20, deltas=[1] * 20)
    raw = json.loads(bodies["spot"])
    raw["data"].pop(10)
    bodies["spot"] = json.dumps(raw).encode()
    at = datetime.fromisoformat(state["data"]["generated_at"])
    await legacy_capture(publisher, bodies, known=at - timedelta(seconds=5))
    roots = {p["series"]["timeframe"]: p["snapshot"] for p in state["data"]["prices"]}
    args = dict(
        asset="BTC",
        product="SPOT",
        as_of=at,
        four_hour_snapshot_id=roots["4h"]["snapshot_id"],
        day_snapshot_id=roots["1d"]["snapshot_id"],
    )
    state["participation"] = (
        await ResearchParticipationComparisonService(publisher).read(**args)
    ).model_dump(mode="json")
    state["participationTrace"] = (
        await ResearchParticipationService(publisher).read(**args, limit=480)
    ).model_dump(mode="json")
    return state


def node(state, code):
    result = subprocess.run(
        ["node", "--input-type=module", "-e", code, RULE_ROOT.as_uri() + "/"],
        input=json.dumps(state),
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


def test_bound_parallel_reads_fail_independently_and_cancel_without_new_requests(
    participation_state,
):
    node(
        participation_state,
        r"""
import assert from 'node:assert/strict';import{readFileSync}from'node:fs';
const{readParticipation:read,
applyParticipationRead:apply,
pruneParticipation:prune,
resetParticipation:reset,
matchesParticipationTrace:matches}=await import(process.argv[1]+'participation_reads.js');
const s=JSON.parse(readFileSync(0,'utf8')),original=structuredClone(s);
assert(matches(s.participationTrace,s));
let live=true,failComparison=false,failTrace=false,calls=[],cancel=false;
const c=new AbortController();
const api=async(path,o)=>{calls.push([path,o]);
assert.equal(o.signal,c.signal);
assert(!o.method);
assert.equal(o.params.as_of,s.data.generated_at);
assert.equal(o.params.four_hour_snapshot_id,s.data.prices[1].snapshot.snapshot_id);
if(cancel){live=false;return null;}
if(path.includes('participation-comparisons')){assert.equal(o.params.limit,12);
assert.equal(o.params.expiry_bars,12);
if(failComparison)throw Error('offline');
return original.participation;
}
assert.equal(o.params.limit,480);
if(failTrace)throw Error('offline');
return original.participationTrace;
};
const args=()=>({api,
asset:s.asset,
product:s.product,
cutoff:s.data.generated_at,
prices:s.data.prices,
signal:c.signal,
current:()=>live});
let result=await read(args());
assert.equal(calls.length,2);
assert.deepEqual(result,
{value:s.participation,
error:false,
trace:s.participationTrace,
traceError:false});
failComparison=true;
result=await read(args());
apply(s,result);
assert(s.participationError);
assert(s.participation);
assert(!s.participationTraceError);
failComparison=false;
failTrace=true;
result=await read(args());
apply(s,result);
assert(!s.participationError);
assert(s.participationTraceError);
assert(s.participationTrace);
// A new root clears old evidence immediately, before a new read can settle.
s.data.prices[1].snapshot.snapshot_id='research-price:'+'f'.repeat(64);prune(s);
assert.equal(s.participation,null);
assert.equal(s.participationTrace,null);
assert(!s.participationError);
assert(!s.participationTraceError);
reset(s);Object.assign(s,structuredClone(original));cancel=true;calls=[];
result=await read(args());
assert.deepEqual(result,{value:null,error:false,trace:null,traceError:false});
c.abort();calls=[];await read(args());assert.equal(calls.length,0);
""",
    )


def test_scope_clock_and_source_mismatch_cannot_produce_a_paired_chart(participation_state):
    node(
        participation_state,
        r"""
import assert from'node:assert/strict';import{readFileSync}from'node:fs';
const{matchesParticipationTrace:matches}=await import(process.argv[1]+'participation_reads.js');
const{participationPanel:panel,
indicatorPanelHTML:html,
participationReadingHTML:details}=await import(process.argv[1]+'participation_presentation.js');
const{classifyParticipation}=await import(process.argv[1]+'participation_context.js');
const s=JSON.parse(readFileSync(0,'utf8')),original=structuredClone(s);
s.participationActive=true;s.participationMode='spot_cvd';s.divergencePane=true;
assert(matches(s.participationTrace,s));assert(panel(s).active);assert(panel(s).pair);
assert(html(s).includes('research-participation-chart'));assert(html(s).includes('USD（供应方）'));
const reading=details(classifyParticipation(s));
assert(reading.includes('数量OI：')&&reading.includes('中间覆盖'));
assert(!reading.includes('仅比较端点存量'));
s.participationTrace.spot_cvd.participation_input_hash='0'.repeat(64);
assert.equal(panel(s).pair,null);assert(html(s).includes('尚未共同绑定'));
Object.assign(s,structuredClone(original));
s.participationTrace.product='SWAP';
assert(!matches(s.participationTrace,s));
Object.assign(s,structuredClone(original));
s.participationTrace.as_of='2099-01-01T00:00:00Z';
assert(!matches(s.participationTrace,s));
Object.assign(s,structuredClone(original));
s.participationTrace.spot_cvd.points[1].close_ms=s.participationTrace.spot_cvd.points[0].close_ms;
assert(!matches(s.participationTrace,s));
Object.assign(s,structuredClone(original));
s.divergencePane=false;
assert(!html(s).includes('<canvas'));
""",
    )


def test_gap_starts_another_canvas_path_and_preserves_raw_comparison(gapped_participation_state):
    node(
        gapped_participation_state,
        r"""
import assert from'node:assert/strict';import{readFileSync}from'node:fs';
const{drawParticipationChart:draw}=await import(process.argv[1]+'participation_chart.js');
const{indicatorPanelHTML:html}=await import(process.argv[1]+'participation_presentation.js');
const s=JSON.parse(readFileSync(0,'utf8'));
s.participationActive=true;s.participationMode='spot_cvd';s.divergencePane=true;
globalThis.window={devicePixelRatio:2};let moves=0,lines=0;
const ctx=new Proxy({moveTo(){moves++;},lineTo(){lines++;}},
{get:(value,key)=>value[key]||(()=>{})});
const canvas={clientWidth:1000,clientHeight:190,dataset:{},
getContext:()=>ctx,closest:()=>null};
draw(canvas,s);
assert.equal(canvas.dataset.traceCount,'19');
assert.equal(canvas.dataset.segmentCount,'2');
assert.equal(moves,6);assert.equal(lines,21);
assert(html(s).includes('不跨缺口比较'));
""",
    )
