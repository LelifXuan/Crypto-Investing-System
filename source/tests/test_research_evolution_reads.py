"""Publication binding and cancellation before/after both asynchronous reads."""

import json
import subprocess
from datetime import timedelta

from test_research_divergence_evolution_capture import staged_request
from test_research_publication import publisher as publisher

from app.services.research_reading_rules import RULE_ROOT


async def test_evolution_reader_rejects_wrong_roots_and_never_falls_back_after_cancel(publisher):
    request, at = await staged_request(publisher)
    script = r"""
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
const {readDivergenceEvolution:read,matchesEvolutionPrices:matches}=await import(process.argv[1]);
const input=JSON.parse(readFileSync(0,'utf8')),state=input.state,value=state.divergenceEvolution;
const scope={asset:state.asset,product:state.product,prices:state.data.prices};
const cutoff=state.data.generated_at,copy=v=>structuredClone(v);
assert(matches(value,scope,cutoff));
// The live workbench contains every asset, with BTC first. Unrelated daily
// rows (including the same asset in another product) cannot replace our head.
const foreignHeads=[['ETH','SPOT'],['BTC','SWAP'],['ETH','SWAP']].map(([asset,product])=>{
 const row=copy(scope.prices[0]);row.series={...row.series,asset,product};
 row.snapshot.snapshot_id='research-price:'+'f'.repeat(64);return row;
});
assert(matches(value,{...scope,prices:[...foreignHeads,...scope.prices]},cutoff));
const faults=[
 v=>v.asset='ETH',v=>v.product='SWAP',v=>v.as_of=input.later,
 v=>v.current.as_of=input.later,v=>v.current.four_hour.first_open_ms++,
 v=>v.current.four_hour.event_time_ms++,v=>v.current.four_hour.history_document='f'.repeat(64),
 v=>v.current.four_hour.source_published_at=input.later,
 v=>v.weekly_four_hour.source_input_hash='f'.repeat(64),
 v=>v.weekly_four_hour.source_history_document='f'.repeat(64),
 v=>v.weekly_four_hour.source_series.product='SWAP',
 v=>v.weekly_four_hour.source_published_at=input.later,
 v=>v.weekly_four_hour.source_available_at='invalid',
 v=>v.weekly_four_hour.first_open_ms++,v=>v.weekly_four_hour.event_time_ms++,
 v=>v.four_hour.current_close_ms++,v=>v.four_hour.previous_as_of=input.later,
 v=>v.dependency_snapshot_ids.push(v.dependency_snapshot_ids[0]),
 v=>v.dependency_snapshot_ids=['research-price:'+'f'.repeat(64)],
];
for(const fault of faults){const v=copy(value);fault(v);assert(!matches(v,scope,cutoff));}
const c=new AbortController();let live=true,calls=[];
let api=async(path,options)=>{calls.push(path);assert.equal(options.signal,c.signal);
 assert.equal(options.params.four_hour_snapshot_id,value.current.four_hour.snapshot_id);
 assert.equal(options.params.day_snapshot_id,value.current.day_snapshot_id);
 assert.equal(options.params.as_of,cutoff);assert.equal(options.force,false);return value;};
const args=()=>({...scope,cutoff,signal:c.signal,current:()=>live,api:(...a)=>api(...a)});
assert.deepEqual(await read(args()),
 {value:value.current,evolution:value,error:false,evolutionError:false});
assert.equal(calls.length,1);
calls=[];
assert.deepEqual(await read({...args(),prices:[...foreignHeads,...scope.prices]}),
 {value:value.current,evolution:value,error:false,evolutionError:false});
assert.equal(calls.length,1);
api=async path=>{calls.push(path);if(path.includes('divergence-evolution'))throw Error('offline');
 return value.current;};
calls=[];assert.deepEqual(await read(args()),
 {value:value.current,evolution:null,error:false,evolutionError:true});
assert.equal(calls.length,2);assert(calls[1].includes('divergence-context'));
api=async()=>{throw Error('offline')};
assert.deepEqual(await read(args()),{value:null,evolution:null,error:true,evolutionError:true});
// A malformed new response may use the independently validated old endpoint.
api=async path=>path.includes('divergence-evolution')?{...value,asset:'ETH'}:value.current;
assert.equal((await read(args())).evolutionError,true);
const empty={value:null,evolution:null,error:false,evolutionError:false};
// Late completion after the UI scope changed cannot commit or start fallback.
calls=[];api=async path=>{calls.push(path);live=false;return value;};
assert.deepEqual(await read(args()),empty);assert.equal(calls.length,1);
live=true;calls=[];api=async path=>{calls.push(path);live=false;throw Error('late');};
assert.deepEqual(await read(args()),empty);assert.equal(calls.length,1);
// Also cancel while the legacy fallback is in flight.
live=true;calls=[];api=async path=>{calls.push(path);if(calls.length===1)throw Error('offline');
 c.abort();return value.current;};
assert.deepEqual(await read(args()),empty);assert.equal(calls.length,2);
calls=[];assert.deepEqual(await read(args()),empty);assert.equal(calls.length,0);
process.stdout.write('binding, fallback and cancellation passed');
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, (RULE_ROOT / "evolution_reads.js").as_uri()],
        input=json.dumps(
            {"state": request.inputs, "later": (at + timedelta(microseconds=1)).isoformat()}
        ),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    assert "passed" in result.stdout
