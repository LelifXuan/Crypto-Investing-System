"""The two model requests share the detail lifecycle and never schedule refresh."""

import json
import subprocess
from pathlib import Path

import pytest

MODULE = (Path(__file__).parents[1] / "app/static/pages/research/model_reads.js").as_uri()


@pytest.mark.parametrize(
    "mode",
    [
        "ok",
        "partial",
        "both",
        "null",
        "wrong_clock",
        "wrong_snapshot",
        "inactive",
        "aborted",
        "late",
        "stale",
        "wrong_history",
    ],
)
def test_scoped_parallel_read_errors_cancellation_and_absent_projection(mode):
    script = (
        f"import{{readClassicModels as read}}from{json.dumps(MODULE)};"
        + """
      const mode=process.argv[1],cutoff='2026-10-21T12:02:00Z',controller=new AbortController();
      const calls=[],series=timeframe=>({asset:'BTC',product:'SPOT',timeframe});
      let active=mode!=='inactive';if(mode==='aborted')controller.abort();
      const prices=['4h','1d'].map(tf=>({series:series(tf),
        status:mode==='stale'?'stale_revalidating':'ready',snapshot:{snapshot_id:tf}}));
      const observations={as_of:cutoff,historical_research:{status:'ready',
        as_of:'2026-10-21T11:59:59.999Z',prices:prices.map(p=>({...p,
          series:mode==='wrong_history'?{...p.series,product:'SWAP'}:p.series,
          snapshot:{snapshot_id:'old:'+p.series.timeframe}}))}};
      const api=async(path,options)=>{
        calls.push({path,params:options.params,sameSignal:options.signal===controller.signal});
        if(mode==='late'){active=false;return null;}
        if(mode==='both'||mode==='partial'&&options.params.timeframe==='4h')
          throw Error('source failed');
        if(mode==='null')return null;
        return {schema_version:'research-classic-model-comparison-v1',
          as_of:mode==='wrong_clock'?'2020-01-01T00:00:00Z':cutoff,
          current:{classic:{snapshot_id:mode==='wrong_snapshot'?'foreign':options.params.snapshot_id}}};
      };
      const result=await read({api,asset:'BTC',product:'SPOT',cutoff,prices,observations,
        signal:controller.signal,current:()=>active});
      process.stdout.write(JSON.stringify({result,calls}));
    """
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, mode],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    data = json.loads(result.stdout)
    values, errors = data["result"]["values"], data["result"]["errors"]
    assert len(data["calls"]) == (0 if mode in {"inactive", "aborted", "stale"} else 2)
    assert all(c["sameSignal"] for c in data["calls"])
    assert all(c["params"]["as_of"] == "2026-10-21T12:02:00Z" for c in data["calls"])
    assert errors["fourHour"] == (mode in {"partial", "both", "wrong_clock", "wrong_snapshot"})
    assert errors["daily"] == (mode in {"both", "wrong_clock", "wrong_snapshot"})
    assert (values["fourHour"] is not None) == (mode in {"ok", "wrong_history"})
    assert (values["daily"] is not None) == (mode in {"ok", "partial", "wrong_history"})
    if mode == "wrong_history":
        assert all("previous_snapshot_id" not in c["params"] for c in data["calls"])
    elif mode == "ok":
        assert {c["params"]["previous_snapshot_id"] for c in data["calls"]} == {"old:4h", "old:1d"}
