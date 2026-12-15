"""Finite horizon combinations retain asymmetric roles and local filters."""

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1] / "app/static/pages/research"


def test_horizon_cases_filters_unknowns_and_source_identity():
    script = """
import assert from 'node:assert/strict';
import {horizonHierarchy,applyHorizonHierarchy} from URI;
const directions=['up','down','mixed','unknown'];
const names={up:'bullish_alignment',down:'bearish_alignment',mixed:'mixed',unknown:'unavailable'};
function frame(tf,ema,vegas) {
 const series={asset:'BTC',product:'SPOT',timeframe:tf};
 return {series,status:'ready',snapshot:{snapshot_id:tf,analysis:{series,input_hash:'hash',
 event_time_ms:100,
 key_levels:[
 {role:'support',price:tf==='1d'?'90':'98'},{role:'resistance',price:tf==='1d'?'110':'102'}]}},
 trend_systems:{formula_version:'ema-vegas-arrangement-v3',confirmation_basis:'period_complete_arrangement',
 history_contiguous:true,ema_maturity:ema==='unknown'?'immature':'ready',vegas_maturity:vegas==='unknown'?'immature':'ready',
 ema_direction:names[ema],vegas_direction:names[vegas]}};
}
const reading={availability:'published',scenarios:[]};
function state(w,d,f,v='mixed') {
 return {asset:'BTC',product:'SPOT',data:{generated_at:new Date(1000).toISOString(),
 prices:[frame('1d',d,v),frame('4h',f,v)]},
 observations:{snapshot_id:'4h',as_of:new Date(1000).toISOString(),weekly_context:{
 formula_version:'complete-utc-week-ema-v1',source_snapshot_id:'1d',source_input_hash:'hash',
 source_series:{asset:'BTC',product:'SPOT',timeframe:'1d'},closed_by_ms:100,event_time_ms:100,status:'ready',
 ema_direction:w,vegas_direction:v,key_levels:[{role:'support',price:'50'},{role:'resistance',price:'150'}]}}};
}
for(const w of directions)for(const d of directions)for(const f of directions)
for(const v of directions) {
 const input=state(w,d,f,v),before=JSON.stringify(input),h=horizonHierarchy(input,reading);
 assert.equal(JSON.stringify(input),before);assert.equal(h.rows.length,3);
 const primary=w==='up'||w==='down'?w:d;
 const blocked=v==='up'&&primary==='down'||v==='down'&&primary==='up';
 assert.equal(h.primarySide,blocked?'unknown':primary==='up'?'long':primary==='down'?'short':'unknown');
 assert.equal(h.rows[0].direction,w);assert.equal(h.rows[1].direction,d);assert.equal(h.rows[2].direction,f);
 for(const row of h.rows){
  assert.equal(row.blocked,(v==='up'&&row.direction==='down')||(v==='down'&&row.direction==='up'));
  if(row.blocked||!['up','down'].includes(row.direction)){assert.equal(row.next,'—');assert.equal(row.invalidation,'—');}
 }
 assert.ok(!('leverage'in h)&&!('positionSize'in h)&&!('permission'in h));
}
const migrated=state('up','down','down');
for(const view of migrated.data.prices)
  view.trend_systems.formula_version='ema-vegas-arrangement-v4';
assert.equal(horizonHierarchy(migrated,reading).rows[0].direction,'unknown');
migrated.observations.weekly_context.formula_version='complete-utc-week-ema-v2';
assert.equal(horizonHierarchy(migrated,reading).rows[0].direction,'up');
const a=horizonHierarchy(state('up','down','down'),reading);
assert.equal(a.title,'长多短空，主多辅空');assert.equal(a.rows[1].role,'countertrend');
assert.match(a.rows[0].next,/周线.*150.00/);assert.match(a.rows[1].next,/日线.*90.00/);
assert.match(a.rows[2].next,/4H.*98.00/);assert.notEqual(a.rows[0].invalidation,a.rows[1].invalidation);
const b=horizonHierarchy(state('down','up','up'),reading);
assert.equal(b.title,'长空短多，主空辅多');
for(const field of ['source_snapshot_id','source_input_hash']){
const s=state('up','down','down');
s.observations.weekly_context[field]='other';
assert.equal(horizonHierarchy(s,reading).rows[0].direction,'unknown');}
const combined={availability:'published',title:'旧主线',implication:'旧说明',next:'旧下一步',
 regime:'aligned',tone:'bullish',reasons:[],inputIds:[],scenarios:[],
 situation:{id:'aligned',groups:{},conflicts:['ETF报告日资金方向与日线相反'],
 nextCheck:{kind:'structure',text:'旧下一步'}}};
const merged=applyHorizonHierarchy(combined,state('down','up','up'));
assert.match(merged.implication,/ETF报告日资金方向/);
assert.equal(merged.tone,'neutral');assert.equal(merged.situation.nextCheck.text,merged.next);
const independent=state('up','down','down');
independent.observations.weekly_context.vegas_direction='up';
const own=horizonHierarchy(independent,reading);
assert.equal(own.primarySide,'long');assert.equal(own.tacticalSide,'short');
assert.equal(own.rows[0].filter,'no_short');assert.equal(own.rows[1].filter,'none');
const evidence={...reading,primaryContext:{focus:'long'},scenarios:[{
 side:'long',status:'structure_observed',next:'多头复测110',invalidationText:'失守90',
 trigger:{price:'110'},invalidation:{price:'90'},research:{state:'structure_observed'}}]};
const selected=horizonHierarchy(state('up','down','down'),evidence);
assert.equal(selected.rows[2].direction,'down');assert.equal(selected.rows[2].pathSide,'long');
assert.equal(selected.rows[2].next,'多头复测110');
assert.match(selected.rows[2].title,/偏多/);assert.doesNotMatch(selected.rows[2].title,/偏空/);
assert.match(selected.rows[2].assessment,/多头.*结构/);
const wrong=state('up','down','down');
wrong.observations.weekly_context.source_series.product='SWAP';
assert.equal(horizonHierarchy(wrong,reading).rows[0].title,'—');
const old=state('up','down','down');old.observationsError=true;
assert.equal(horizonHierarchy(old,reading).rows[0].title,'—');
assert.ok(horizonHierarchy(state('up','down','down'),{...reading,availability:'last_known'}).rows.every(r=>r.title==='—'));
""".replace("URI", json.dumps((ROOT / "horizons.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
