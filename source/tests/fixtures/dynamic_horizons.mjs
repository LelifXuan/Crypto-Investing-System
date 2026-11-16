import assert from 'node:assert/strict';
import {dynamicHorizonHierarchy as classify} from 'DYNAMIC_URI';
const d=['up','down','mixed','unknown'],names={up:'bullish_alignment',down:'bearish_alignment',mixed:'mixed',unknown:'unavailable'};
function frame(tf,ema,vegas){
 const series={asset:'BTC',product:'SPOT',timeframe:tf};
 return {series,status:'ready',snapshot:{snapshot_id:tf,analysis:{series,input_hash:'hash',event_time_ms:100,key_levels:[{role:'support',price:tf==='1d'?'90':'98'},{role:'resistance',price:tf==='1d'?'110':'102'}]}},trend_systems:{formula_version:'ema-vegas-arrangement-v3',confirmation_basis:'period_complete_arrangement',history_contiguous:true,ema_maturity:ema==='unknown'?'immature':'ready',vegas_maturity:vegas==='unknown'?'immature':'ready',ema_direction:names[ema],vegas_direction:names[vegas]}};
}
function state(directions,vegas){return {asset:'BTC',product:'SPOT',data:{generated_at:new Date(1000).toISOString(),prices:[frame('1d',directions[1],vegas[1]),frame('4h',directions[2],vegas[2])]},observations:{snapshot_id:'4h',as_of:new Date(1000).toISOString(),weekly_context:{formula_version:'complete-utc-week-ema-v1',source_snapshot_id:'1d',source_input_hash:'hash',source_series:{asset:'BTC',product:'SPOT',timeframe:'1d'},closed_by_ms:100,event_time_ms:100,status:'ready',ema_direction:directions[0],vegas_direction:vegas[0],key_levels:[{role:'support',price:'50'},{role:'resistance',price:'150'}]}}};}
const periods=['1w','1d','4h'],reading={availability:'published',scenarios:[]},oracle=[];let cases=0;
for(const w of d)for(const day of d)for(const four of d)
for(const vw of d)for(const vd of d)for(const vf of d){
 const directions=[w,day,four],vegas=[vw,vd,vf],input=state(directions,vegas),before=JSON.stringify(input),r=classify(input,reading);
 const index=directions.findIndex(x=>['up','down'].includes(x));
 const blocked=i=>['up','down'].includes(vegas[i])&&directions[i]!==vegas[i];
 assert.equal(JSON.stringify(input),before);
 assert.equal(r.primaryTimeframe,index===-1?null:periods[index]);
 const tactical=index===-1?-1:directions.findIndex((x,i)=>i>index&&['up','down'].includes(x)&&x!==directions[index]);
 assert.equal(r.tacticalTimeframe,tactical===-1?null:periods[tactical]);
 assert.equal(r.primarySide,index<0||blocked(index)?'unknown':directions[index]==='up'?'long':'short');
 assert.equal(r.tacticalSide,tactical<0||blocked(tactical)?'unknown':directions[tactical]==='up'?'long':'short');
 assert.equal(r.rows.filter(x=>x.role==='primary').length,index<0?0:1);
 for(let i=0;i<3;i++){
  assert.equal(r.rows[i].direction,directions[i]);assert.equal(r.rows[i].vegas,vegas[i]);
  if(['up','down'].includes(directions[i]))assert.equal(r.rows[i].motionBlocked,blocked(i));
  if(i===tactical)assert.equal(r.rows[i].role,'countertrend');
 }
 assert.ok(!('leverage'in r)&&!('positionSize'in r)&&!('hedge'in r));cases++;
 oracle.push({rows:r.rows.map(({timeframe,direction,vegas,pathSide,blocked})=>({timeframe,direction,vegas,pathSide,blocked})),expected:{...Object.fromEntries(['version','title','regime','primaryTimeframe','tacticalTimeframe','primarySide','tacticalSide'].map(key=>[key,r[key]])),rows:r.rows.map(({role,motionBlocked,pathLabel,title})=>({role,motionBlocked,pathLabel,title}))}});
}
const sample=classify(state(['unknown','up','down'],['unknown','mixed','mixed']),reading);
assert.equal(sample.title,'日线多头主线，4H回调；主多辅空');
assert.equal(sample.rows[1].role,'primary');assert.equal(sample.rows[2].role,'countertrend');
const four=classify(state(['unknown','mixed','up'],['unknown','mixed','mixed']),reading);
assert.equal(four.primaryTimeframe,'4h');assert.equal(four.primarySide,'long');
const focus=classify(state(['unknown','up','down'],['unknown','mixed','mixed']),{...reading,primaryContext:{focus:'long'},scenarios:[{side:'long',status:'structure_observed',next:'收复110',invalidationText:'失守90',trigger:{price:'110'},invalidation:{price:'90'},research:{state:'structure_observed'}}]});
assert.equal(focus.rows[2].direction,'down');assert.equal(focus.rows[2].pathSide,'long');
assert.equal(focus.rows[2].pathLabel,'多头触发观察');assert.equal(focus.rows[2].next,'收复110');
const stale=classify(state(['up','down','down'],['mixed','mixed','mixed']),{...reading,availability:'last_known'});
assert.equal(stale.primaryTimeframe,null);assert.equal(stale.title,'—');
process.stdout.write(JSON.stringify(oracle));
