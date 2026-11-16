// One read-only macro request; share the page's cancellation and generation.
import { macroMicros } from './macro_release_context.js';
const same=(a,b)=>macroMicros(a)!==null&&macroMicros(a)===macroMicros(b);
function priceIds(prices,asset,product,cutoff) {
  const ids={};
  for(const period of ['4h','1d']){
    const view=prices?.find(v=>v.series?.asset===asset&&v.series?.product===product&&v.series?.timeframe===period),p=view?.snapshot;
    if(!p||!/^research-price:[0-9a-f]{64}$/.test(p.snapshot_id))continue;
    const published=macroMicros(p.published_at),available=macroMicros(p.analysis?.available_at),limit=macroMicros(cutoff);
    if(limit!==null&&published!==null&&available!==null&&published<=limit&&available<=limit)ids[period]=p.snapshot_id;
  }
  return ids;
}
function frameMatches(frame,ids,cutoff) {
  return frame&&same(frame.as_of,cutoff)&&Array.isArray(frame.events)&&frame.events.length<=4
    &&frame.events.every(e=>['cpi','ppi'].includes(e.release)&&Array.isArray(e.comparisons)&&e.comparisons.length===4&&Array.isArray(e.reactions)
      &&e.reactions.every(r=>r.snapshot_id===null||r.snapshot_id===ids[r.series?.timeframe]));
}
export async function readMacroReleases({api,asset,product,cutoff,prices,observations,signal,current}) {
  const empty={value:null,error:false};
  if(macroMicros(cutoff)===null||signal.aborted||!current())return empty;
  const ids=priceIds(prices,asset,product,cutoff),o=observations;
  const h=o&&same(o.as_of,cutoff)&&o.series?.asset===asset&&o.series?.product===product&&o.snapshot_id===ids['4h']?o.historical_research:null;
  const historical=h&&['ready','partial'].includes(h.status)&&h.schema_version==='research-historical-inputs-v1'
    &&h.asset===asset&&h.product===product&&same(h.current_as_of,cutoff)&&macroMicros(h.as_of)!==null&&macroMicros(h.as_of)<=macroMicros(cutoff)
    &&h.current_snapshot_id===ids['4h']&&(h.current_day_snapshot_id||null)===(ids['1d']||null)&&Array.isArray(h.prices)
    &&h.prices.every(p=>p.series?.asset===asset&&p.series?.product===product)?h:null;
  const old=historical?priceIds(historical.prices,asset,product,historical.as_of):{};
  try{
    const value=await api(`/research/macro-release-context/${asset}`,{signal,params:{product,as_of:cutoff,
      ...(ids['4h']?{four_hour_snapshot_id:ids['4h']}:{}),...(ids['1d']?{day_snapshot_id:ids['1d']}:{}),
      ...(historical?{previous_as_of:historical.as_of,...(old['4h']?{previous_four_hour_snapshot_id:old['4h']}:{}),...(old['1d']?{previous_day_snapshot_id:old['1d']}:{})}:{})},force:false,ttl:3600});
    if(signal.aborted||!current()||value===null)return empty;
    if(value?.schema_version!=='research-macro-analysis-v1'||value.source_scope!=='global_releases_plus_bound_market_prices'||value.asset!==asset||value.product!==product
      ||!frameMatches(value.current,ids,cutoff)||(historical?!frameMatches(value.previous,old,historical.as_of):value.previous!==null))throw Error('Macro scope mismatch');
    return {value,error:false};
  }catch(error){return {value:null,error:error?.name!=='AbortError'&&!signal.aborted&&current()};}
}
