"""Optional FOMC reads are bound, read-only and discard cancelled generations."""

import json
import subprocess
from copy import deepcopy

import pytest
from test_research_fomc import registered as registered
from test_research_fomc_capture import candidate
from test_research_publication import publisher as publisher

from app.services.research_reading_rules import RULE_ROOT


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "network",
        "scope",
        "cutoff",
        "root",
        "method",
        "duplicate",
        "previous",
        "abort_before",
        "abort_after",
        "generation",
        "no_cutoff",
        "history",
    ],
)
async def test_bound_read_cancellation_and_errors(publisher, registered, fault):
    state = await candidate(publisher, registered)
    before = deepcopy(state)
    script = """import{readFileSync}from'node:fs';
      const {readFomcHistory}=await import(process.argv[1]);
      const {state,fault}=JSON.parse(readFileSync(0,'utf8')),life=new AbortController();
      const calls=[],payload=structuredClone(state.fomcContext);let live=true,observations=null;
      const at=state.data.generated_at;
      const ids=Object.fromEntries(state.data.prices
        .map(v=>[v.series.timeframe,v.snapshot.snapshot_id]));
      if(fault==='history'){
        const previous=new Date(Date.parse(at)-1000).toISOString();
        observations={as_of:at,series:{asset:state.asset,product:state.product},snapshot_id:ids['4h'],
          historical_research:{status:'ready',schema_version:'research-historical-inputs-v1',asset:state.asset,
            product:state.product,current_as_of:at,as_of:previous,current_snapshot_id:ids['4h'],
            current_day_snapshot_id:ids['1d'],prices:state.data.prices}};
        payload.previous={...structuredClone(payload.current),as_of:previous,events:[]};
      }
      const api=async(path,options)=>{
        calls.push({path,params:options.params,method:options.method||'GET',force:options.force,
          sameSignal:options.signal===life.signal});
        if(fault==='network')throw Error('network');
        if(fault==='scope')payload.product='SWAP';
        if(fault==='cutoff')payload.current.as_of='2026-10-01T00:00:00Z';
        if(fault==='root')payload.current.events[0].reactions[0].snapshot_id='research-price:'+'0'.repeat(64);
        if(fault==='method')payload.decision_verification_version='unknown';
        if(fault==='duplicate')payload.current.events.push(payload.current.events[0]);
        if(fault==='previous')payload.previous=structuredClone(payload.current);
        if(fault==='abort_after')life.abort();
        if(fault==='generation')live=false;
        return payload;
      };
      if(fault==='abort_before')life.abort();
      const result=await readFomcHistory({api,asset:state.asset,product:state.product,
        cutoff:fault==='no_cutoff'?null:at,prices:state.data.prices,observations,
        signal:life.signal,current:()=>live});
      process.stdout.write(JSON.stringify({result,calls,state}));"""
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            script,
            (RULE_ROOT / "fomc_reads.js").as_uri(),
        ],
        input=json.dumps(dict(state=state, fault=fault)),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    outcome = json.loads(result.stdout)
    assert outcome["state"] == before
    no_request = fault in {"abort_before", "no_cutoff"}
    assert len(outcome["calls"]) == (0 if no_request else 1)
    if outcome["calls"]:
        call = outcome["calls"][0]
        assert call["method"] == "GET" and call["sameSignal"] and call["force"] is False
        assert call["path"] == "/research/fomc-context/BTC"
        assert call["params"]["product"] == "SPOT"
        assert call["params"]["as_of"] == state["data"]["generated_at"]
        assert ("previous_as_of" in call["params"]) == (fault == "history")
    if fault in {"none", "history"}:
        assert outcome["result"]["value"]["asset"] == "BTC"
        assert outcome["result"]["error"] is False
    else:
        assert outcome["result"] == dict(
            value=None,
            error=fault not in {"abort_before", "abort_after", "generation", "no_cutoff"},
        )


@pytest.mark.parametrize(
    "change", ["failed", "empty", "older", "future", "scope", "root", "missing", "reset"]
)
async def test_policy_last_known_is_bounded_to_market_cutoff_and_root(
    publisher, registered, change
):
    state = await candidate(publisher, registered)
    original = deepcopy(state)
    script = """import{readFileSync}from'node:fs';
      const {applyFomcRead,pruneFomc,resetFomc}=await import(process.argv[1]);
      const {state,change}=JSON.parse(readFileSync(0,'utf8'));
      const original=JSON.stringify(state.fomcContext);
      if(change==='failed')applyFomcRead(state,{value:null,error:true});
      if(change==='empty'){
        const value=structuredClone(state.fomcContext);value.current.events=[];
        applyFomcRead(state,{value,error:false});
      }
      if(change==='older'||change==='future'){
        const offset=change==='older'?1000:-1000;
        state.data.generated_at=new Date(Date.parse(state.data.generated_at)+offset).toISOString();
      }
      if(change==='scope')state.asset='ETH';
      if(change==='root')state.fomcContext.current.events[0].reactions[0].snapshot_id='research-price:'+'0'.repeat(64);
      if(change==='missing')state.data.generated_at=null;
      if(change==='reset')resetFomc(state);else pruneFomc(state);
      process.stdout.write(JSON.stringify({context:state.fomcContext,error:state.fomcContextError,
        preserved:JSON.stringify(state.fomcContext)===original}));"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, (RULE_ROOT / "fomc_reads.js").as_uri()],
        input=json.dumps(dict(state=state, change=change)),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    value = json.loads(result.stdout)
    keep = change in {"failed", "empty", "older"}
    assert value == dict(
        context=original["fomcContext"] if keep else None, error=keep, preserved=keep
    )
