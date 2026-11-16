// Bound publication reads share the existing detail abort/generation.
import { macroMicros } from "./macro_release_context.js";
import { matchesDivergencePrices, readDivergences } from "./divergence_reads.js";
const identity=(a,b)=>['asset','product','timeframe','provider','quote','bar_timezone'].every(k=>a?.[k]===b?.[k]);
export function matchesEvolutionPrices(value,scope,cutoff){
  try{
  if(value?.schema_version!=='research-divergence-evolution-v1'||value.asset!==scope.asset||value.product!==scope.product
    ||value.current?.schema_version!=='research-divergence-context-v1'||!matchesDivergencePrices(value.current,scope)||macroMicros(value.as_of)===null
    ||macroMicros(value.as_of)!==macroMicros(cutoff)||macroMicros(value.current.as_of)!==macroMicros(cutoff)
    ||!Array.isArray(value.dependency_snapshot_ids)||value.dependency_snapshot_ids.length>6
    ||new Set(value.dependency_snapshot_ids).size!==value.dependency_snapshot_ids.length
    ||value.dependency_snapshot_ids.some(id=>!/^research-price:[0-9a-f]{64}$/.test(id)))return false;
  const day=scope.prices.find(p=>p.series?.asset===scope.asset&&p.series?.product===scope.product&&p.series?.timeframe==='1d')?.snapshot;
  for(const [frame,weekly,change] of [[value.current.four_hour,value.weekly_four_hour,value.four_hour],[value.current.daily,value.weekly_daily,value.daily]]){
    if(!frame){if(weekly||change)return false;continue;}
    const snapshot=scope.prices.find(p=>identity(p.series,frame.series))?.snapshot;
    if(!snapshot||frame.snapshot_id!==snapshot.snapshot_id||frame.input_hash!==snapshot.analysis.input_hash
      ||frame.event_time_ms!==snapshot.analysis.event_time_ms||frame.first_open_ms!==snapshot.analysis.first_open_ms
      ||frame.history_document!==snapshot.history_document||!identity(frame.series,snapshot.analysis.series)
      ||macroMicros(frame.source_available_at)!==macroMicros(snapshot.analysis.available_at)
      ||macroMicros(frame.source_published_at)!==macroMicros(snapshot.published_at))return false;
    if(frame.status!=='ready'&&!weekly&&!change)continue;
    if(!weekly||!change||weekly.snapshot_id!==frame.snapshot_id||weekly.input_hash!==frame.input_hash
      ||weekly.event_time_ms!==frame.event_time_ms||weekly.first_open_ms!==frame.first_open_ms||!identity(weekly.series,frame.series)
      ||change.current_snapshot_id!==frame.snapshot_id||change.current_close_ms!==frame.event_time_ms||!identity(change.series,frame.series)
      ||macroMicros(weekly.as_of)!==macroMicros(cutoff)||!value.dependency_snapshot_ids.includes(frame.snapshot_id))return false;
    if(weekly.source_snapshot_id&&(!day||weekly.source_snapshot_id!==day.snapshot_id
      ||weekly.source_input_hash!==day.analysis.input_hash||weekly.source_history_document!==day.history_document
      ||!identity(weekly.source_series,day.analysis.series)
      ||macroMicros(weekly.source_available_at)!==macroMicros(day.analysis.available_at)
      ||macroMicros(weekly.source_published_at)!==macroMicros(day.published_at)
      ||macroMicros(weekly.source_available_at)===null||macroMicros(weekly.source_published_at)===null
      ||macroMicros(weekly.source_available_at)>macroMicros(weekly.source_published_at)
      ||macroMicros(weekly.source_published_at)>macroMicros(cutoff)
      ||!value.dependency_snapshot_ids.includes(day.snapshot_id)))return false;
    if(change.previous_as_of&&(macroMicros(change.previous_as_of)===null
      ||macroMicros(change.previous_as_of)>=BigInt(frame.event_time_ms)*1000n))return false;
  }
  return true;
  }catch{return false;}
}
export async function readDivergenceEvolution(args){
  const {api,asset,product,cutoff,prices,signal,current}=args;
  const four=prices?.find(p=>p.series?.asset===asset&&p.series?.product===product&&p.series?.timeframe==='4h')?.snapshot;
  const day=prices?.find(p=>p.series?.asset===asset&&p.series?.product===product&&p.series?.timeframe==='1d')?.snapshot;
  const none={value:null,evolution:null,error:false,evolutionError:false};
  if(!four||!cutoff||signal.aborted||!current())return none;
  try{
    const read=await api(`/research/divergence-evolution/${asset}`,{signal,params:{product,as_of:cutoff,four_hour_snapshot_id:four.snapshot_id,...(day?{day_snapshot_id:day.snapshot_id}:{})},force:false,ttl:3600});
    if(signal.aborted||!current())return none;
    if(!matchesEvolutionPrices(read,{asset,product,prices},cutoff))throw new Error('Evolution scope mismatch');
    return {value:read.current,evolution:read,error:false,evolutionError:false};
  }catch(error){
    if(signal.aborted||!current()||error?.name==='AbortError')return none;
    const fallback=await readDivergences(args);
    if(signal.aborted||!current())return none;
    return {...fallback,evolution:null,evolutionError:true};
  }
}
