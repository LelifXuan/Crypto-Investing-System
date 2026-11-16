import { macroMicros } from "./macro_release_context.js";
export function matchesDivergencePrices(value,{asset,product,prices}){
  const four=prices?.find(p=>p.series?.asset===asset&&p.series?.product===product&&p.series?.timeframe==='4h')?.snapshot;
  const day=prices?.find(p=>p.series?.asset===asset&&p.series?.product===product&&p.series?.timeframe==='1d')?.snapshot;
  return Boolean(value&&four&&value.asset===asset&&value.product===product&&value.four_hour?.snapshot_id===four.snapshot_id
    &&value.four_hour?.input_hash===four.analysis.input_hash&&value.day_snapshot_id===(day?.snapshot_id||null));
}
export function validDivergenceTrace(value,snapshot){
  const frame=value?.frame,a=snapshot?.analysis;
  return value?.schema_version==='research-divergence-trace-v1'&&a&&frame?.snapshot_id===snapshot.snapshot_id&&frame.input_hash===a.input_hash
    &&frame.event_time_ms===a.event_time_ms&&frame.first_open_ms===a.first_open_ms
    &&['asset','product','timeframe','provider','quote','bar_timezone'].every(k=>frame.series?.[k]===a.series?.[k])
    &&frame.history_document===snapshot.history_document&&Array.isArray(value.points)&&value.points.length<=480
    &&(frame.status==='ready'?value.points.length>0:value.points.length===0)
    &&value.points.every((p,i)=>p.open_ms===frame.event_time_ms-(value.points.length-i)*(a.series.timeframe==='4h'?14400000:86400000)
      &&['dif','histogram','rsi'].every(k=>p[k]===null||typeof p[k]==='string'&&p[k].length<=400&&/^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(p[k])&&Number.isFinite(Number(p[k]))));
}
export async function readDivergences({api,asset,product,cutoff,prices,signal,current}){
  const four=prices?.find(p=>p.series?.asset===asset&&p.series?.product===product&&p.series?.timeframe==='4h')?.snapshot;
  const day=prices?.find(p=>p.series?.asset===asset&&p.series?.product===product&&p.series?.timeframe==='1d')?.snapshot;
  if(!four||!cutoff||signal.aborted||!current())return {value:null,error:false};
  try{
    const value=await api(`/research/divergence-context/${asset}`,{signal,params:{product,as_of:cutoff,four_hour_snapshot_id:four.snapshot_id,...(day?{day_snapshot_id:day.snapshot_id}:{})},force:false,ttl:3600});
    if(signal.aborted||!current())return {value:null,error:false};
    if(value?.schema_version!=='research-divergence-context-v1'||!matchesDivergencePrices(value,{asset,product,prices})
      ||macroMicros(value.as_of)!==macroMicros(cutoff))throw new Error('Divergence scope mismatch');
    return {value,error:false};
  }catch(error){return {value:null,error:error?.name!=='AbortError'};}
}
