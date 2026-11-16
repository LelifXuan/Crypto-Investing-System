"""Macro loading binds exact clocks and price IDs, without timers or source jobs."""

import json
import subprocess
from pathlib import Path

import pytest

MODULE = (Path(__file__).parents[1] / "app/static/pages/research/macro_reads.js").as_uri()


@pytest.mark.parametrize(
    "mode",
    [
        "ok",
        "partial",
        "failed",
        "null",
        "inactive",
        "aborted",
        "late",
        "clock",
        "scope",
        "price",
        "history",
        "no_prices",
        "wrong_history",
    ],
)
def test_macro_scope_source_failures_and_cancellation(mode):
    source = f"import{{readMacroReleases as read}}from{json.dumps(MODULE)};"
    source += r"""
    const mode=process.argv[1],abort=new AbortController(),calls=[];
    const cutoff='2026-10-22T01:00:00.000001Z',prior='2026-10-21T23:59:59.999Z';
    const id=s=>'research-price:'+s.repeat(64);
    const series=timeframe=>({asset:'BTC',product:'SPOT',timeframe});
    const prices=mode==='no_prices'?[]:['4h','1d'].map((p,i)=>({
      series:series(p),status:'ready',snapshot:{snapshot_id:id(i?'b':'a'),
      published_at:'2026-10-22T00:00:00Z',analysis:{available_at:'2026-10-22T00:00:00Z'}}}));
    const old=['4h','1d'].map((p,i)=>({series:series(p),snapshot:{snapshot_id:id(i?'d':'c'),
      published_at:'2026-10-21T20:00:00Z',analysis:{available_at:'2026-10-21T20:00:00Z'}}}));
    const observations=['history','partial','wrong_history'].includes(mode)?{
      as_of:cutoff,series:series('4h'),snapshot_id:id('a'),historical_research:{
        schema_version:'research-historical-inputs-v1',status:mode==='partial'?'partial':'ready',
        asset:'BTC',product:mode==='wrong_history'?'SWAP':'SPOT',current_as_of:cutoff,
        current_snapshot_id:id('a'),current_day_snapshot_id:id('b'),as_of:prior,prices:old}}:null;
    let active=mode!=='inactive';if(mode==='aborted')abort.abort();
    const frame=(as_of,identities)=>({as_of,events:[{release:'cpi',comparisons:[{},{},{},{}],
      reactions:identities.map(([p,identity])=>({snapshot_id:identity,series:series(p)}))}]});
    const api=async(path,options)=>{
      calls.push({path,params:options.params,sameSignal:options.signal===abort.signal,
        force:options.force});
      if(mode==='failed')throw Error('source unavailable');if(mode==='null')return null;
      if(mode==='late'){active=false;return null;}
      const selected=[['4h',options.params.four_hour_snapshot_id],
        ['1d',options.params.day_snapshot_id]].filter(([,v])=>v);
      if(mode==='price')selected[0][1]=id('f');
      const current=frame(mode==='clock'?'2026-10-22T01:00:00.000002Z':cutoff,selected);
      const previous=options.params.previous_as_of
        ?frame(prior,[['4h',id('c')],['1d',id('d')]]):null;
      return {schema_version:'research-macro-analysis-v1',
        source_scope:'global_releases_plus_bound_market_prices',
        asset:mode==='scope'?'ETH':'BTC',product:'SPOT',current,previous};
    };
    const value=await read({api,asset:'BTC',product:'SPOT',cutoff,prices,observations,
      signal:abort.signal,current:()=>active});
    process.stdout.write(JSON.stringify({value,calls}));
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", source, mode],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    value = json.loads(result.stdout)
    assert len(value["calls"]) == (0 if mode in {"inactive", "aborted"} else 1)
    assert value["value"]["error"] == (mode in {"failed", "clock", "scope", "price"})
    assert all(c["sameSignal"] and c["force"] is False for c in value["calls"])
    if value["calls"]:
        params = value["calls"][0]["params"]
        assert params["as_of"] == "2026-10-22T01:00:00.000001Z"
        assert ("previous_as_of" in params) == (mode in {"history", "partial"})
        if mode == "no_prices":
            assert set(params) == {"product", "as_of"}
    assert (value["value"]["value"] is not None) == (
        mode in {"ok", "history", "partial", "no_prices", "wrong_history"}
    )
