// Read-only optional evidence; shares the detail controller's generation/abort.
import {macroMicros} from './macro_release_context.js';
import {classifyFomcHistory} from './fomc_history.js';
const same=(a,b)=>macroMicros(a)!==null&&macroMicros(a)===macroMicros(b);
function priceIds(prices,asset,product,cutoff){
  const ids={},limit=macroMicros(cutoff);
  for(const timeframe of ['4h','1d']){
    const view=prices?.find(v=>v.series?.asset===asset&&v.series?.product===product&&v.series?.timeframe===timeframe),p=view?.snapshot;
    if(!p||!/^research-price:[0-9a-f]{64}$/.test(p.snapshot_id))continue;
    const series=p.analysis?.series,published=macroMicros(p.published_at),available=macroMicros(p.analysis?.available_at);
    if(series?.asset===asset&&series.product===product&&series.timeframe===timeframe
      &&limit!==null&&published!==null&&available!==null&&published<=limit&&available<=limit)ids[timeframe]=p.snapshot_id;
  }
  return ids;
}
function boundHistory(observations,asset,product,cutoff,ids){
  const o=observations,h=o?.historical_research;
  return o&&same(o.as_of,cutoff)&&o.series?.asset===asset&&o.series.product===product&&o.snapshot_id===ids['4h']
    &&h&&['ready','partial'].includes(h.status)&&h.schema_version==='research-historical-inputs-v1'
    &&h.asset===asset&&h.product===product&&same(h.current_as_of,cutoff)&&macroMicros(h.as_of)!==null&&macroMicros(h.as_of)<=macroMicros(cutoff)
    &&h.current_snapshot_id===ids['4h']&&(h.current_day_snapshot_id||null)===(ids['1d']||null)&&Array.isArray(h.prices)
    &&h.prices.every(p=>p.series?.asset===asset&&p.series.product===product)?h:null;
}
function frameMatches(frame,ids,cutoff,asset,product){
  return frame&&same(frame.as_of,cutoff)&&frame.history_scope==='latest_8_known_decisions'
    &&typeof frame.scan_limited==='boolean'&&Array.isArray(frame.issues)&&frame.issues.length<=64
    &&Array.isArray(frame.source_errors)&&frame.source_errors.length<=2&&Array.isArray(frame.events)&&frame.events.length<=8
    &&new Set(frame.events.map(e=>e.decision?.fact_id)).size===frame.events.length
    &&frame.events.every(e=>Array.isArray(e.reactions)&&e.reactions.length===2
      &&e.reactions.every((r,i)=>r.series?.asset===asset&&r.series?.product===product
        &&r.series?.timeframe===['4h','1d'][i]&&(r.snapshot_id===null||r.snapshot_id===ids[r.series.timeframe])));
}
export async function readFomcHistory({api,asset,product,cutoff,prices,observations,signal,current}){
  const empty={value:null,error:false};
  if(macroMicros(cutoff)===null||signal.aborted||!current())return empty;
  const ids=priceIds(prices,asset,product,cutoff),history=boundHistory(observations,asset,product,cutoff,ids);
  const previous=history?priceIds(history.prices,asset,product,history.as_of):{};
  try{
    const value=await api(`/research/fomc-context/${asset}`,{signal,params:{product,as_of:cutoff,
      ...(ids['4h']?{four_hour_snapshot_id:ids['4h']}:{}),...(ids['1d']?{day_snapshot_id:ids['1d']}:{}),
      ...(history?{previous_as_of:history.as_of,...(previous['4h']?{previous_four_hour_snapshot_id:previous['4h']}:{}),
        ...(previous['1d']?{previous_day_snapshot_id:previous['1d']}:{})}:{})},force:false,ttl:3600});
    if(signal.aborted||!current()||value===null)return empty;
    if(value?.asset!==asset||value.product!==product||!frameMatches(value.current,ids,cutoff,asset,product)
      ||(history?!frameMatches(value.previous,previous,history.as_of,asset,product):value.previous!==null)
      ||classifyFomcHistory({asset,product,data:{generated_at:cutoff,prices},fomcContext:value,fomcContextError:false}).status==='unavailable')throw Error('FOMC scope mismatch');
    return {value,error:false};
  }catch(error){return {value:null,error:error?.name!=='AbortError'&&!signal.aborted&&current()};}
}
export function resetFomc(state){state.fomcContext=null;state.fomcContextError=false;state.fomcReading=false;}
export function pruneFomc(state){
  const value=state.fomcContext;if(!value)return;
  const cutoff=macroMicros(state.data?.generated_at),at=macroMicros(value.current?.as_of);
  if(value.asset!==state.asset||value.product!==state.product||cutoff===null||at===null||at>cutoff){resetFomc(state);return;}
  if(at===cutoff&&!frameMatches(value.current,priceIds(state.data?.prices,state.asset,state.product,state.data.generated_at),state.data.generated_at,state.asset,state.product)){resetFomc(state);return;}
  if(at<cutoff)state.fomcContextError=true;
}
export function applyFomcRead(state,result){
  pruneFomc(state);
  const next=result?.value;
  if(next&&(next.current.events.length||!state.fomcContext?.current?.events?.length)){
    state.fomcContext=next;state.fomcContextError=false;
  }else if(result?.error||next)state.fomcContextError=true;
}
