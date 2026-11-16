
const {readDivergences,validDivergenceTrace,matchesDivergencePrices}=await import(CLIENT);
import{readFileSync}from'node:fs';
const {state,frame,trace}=JSON.parse(readFileSync(0,'utf8')),clone=v=>JSON.parse(JSON.stringify(v));
const signal=new AbortController().signal,options={asset:state.asset,product:state.product,cutoff:state.data.generated_at,prices:state.data.prices,signal,current:()=>true};
const snap=state.data.prices.find(p=>p.series.timeframe==='4h').snapshot;
const good=await readDivergences({...options,api:async()=>frame});
if(good.error||good.value.four_hour.snapshot_id!==snap.snapshot_id)throw Error('valid scope lost');
if(!matchesDivergencePrices(frame,{asset:state.asset,product:state.product,prices:state.data.prices}))throw Error('valid price roots rejected');
const revisedPrices=clone(state.data.prices);
revisedPrices.find(p=>p.series.timeframe==='4h').snapshot.snapshot_id='revised';
if(matchesDivergencePrices(frame,{asset:state.asset,product:state.product,prices:revisedPrices}))throw Error('superseded price root retained');
for(const change of [v=>v.asset='ETH',v=>v.four_hour.input_hash='f'.repeat(64),v=>v.as_of=v.as_of.replace('12:01:00','12:01:01')]){
 const bad=clone(frame);change(bad);const r=await readDivergences({...options,api:async()=>bad});if(!r.error||r.value!==null)throw Error('bad identity accepted');
}
let current=true,resolve;const pending=readDivergences({...options,current:()=>current,api:()=>new Promise(r=>resolve=r)});current=false;resolve(frame);
if((await pending).value!==null)throw Error('late generation committed');
if(!validDivergenceTrace(trace,snap))throw Error('valid trace rejected');
for(const change of [v=>v.points[0].open_ms++,v=>v.points[0].dif='',v=>v.frame.input_hash='f'.repeat(64),v=>v.points[0].rsi=50]){
 const bad=clone(trace);change(bad);if(validDivergenceTrace(bad,snap))throw Error('bad trace accepted');
}
process.stdout.write('validated');
