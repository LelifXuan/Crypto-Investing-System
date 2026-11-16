// Read-only archive projections share the workbench detail cancellation scope.
import { macroMicros } from "./macro_release_context.js";
import { matchesCompressionPrices, matchesCompressionEpisode } from "./compression_context.js";

const slots=[['4h','fourHour'],['1d','daily']];
const blank=()=>({value:null,error:false,episodes:{fourHour:null,daily:null},episodeErrors:{fourHour:false,daily:false}});
const native=(state,tf)=>state.data?.prices?.find(p=>p.series?.asset===state.asset&&p.series?.product===state.product&&p.series?.timeframe===tf)?.snapshot;
export function pruneCompression(state){
  if(state.compression&&!matchesCompressionPrices(state.compression,state))state.compression=null;
  for(const [tf,key] of slots)if(state.compressionEpisodes?.[key]&&!matchesCompressionEpisode(state.compressionEpisodes[key],state,tf))state.compressionEpisodes[key]=null;
}
export function resetCompression(state){
  Object.assign(state,{compression:null,compressionError:false,compressionEpisodes:{fourHour:null,daily:null},compressionEpisodeErrors:{fourHour:false,daily:false}});
}
export function applyCompressionRead(state,result){
  pruneCompression(state);
  if(result?.value&&matchesCompressionPrices(result.value,state)){state.compression=result.value;state.compressionError=false;}
  else state.compressionError=Boolean(result?.error);
  for(const [,key] of slots){
    const tf=key==='fourHour'?'4h':'1d';
    if(result?.episodes?.[key]&&matchesCompressionEpisode(result.episodes[key],state,tf)){state.compressionEpisodes[key]=result.episodes[key];state.compressionEpisodeErrors[key]=false;}
    else if(!result?.episodeErrors?.[key]&&!state.compressionEpisodes[key]){state.compressionEpisodes[key]=null;state.compressionEpisodeErrors[key]=false;}
    else state.compressionEpisodeErrors[key]=true;
  }
  // Existing workbench refresh jobs can supersede the recorder's first detail
  // request. A later bound read may acknowledge its receipt without replaying
  // the POST or changing either clock.
  const receipt=state.compressionReceipt?.episode,key=state.timeframe==='1d'?'daily':'fourHour';
  const observed=state.compressionEpisodes[key];
  if(receipt&&observed?.episode?.episode_id===receipt.episode_id
    &&receipt.request.asset===state.asset&&receipt.request.product===state.product
    &&receipt.request.timeframe===state.timeframe
    &&macroMicros(state.data?.generated_at)>=macroMicros(receipt.recorded_at)){
    state.compressionRecordMessage='箱体已记录并纳入刷新后的判断；仅从实际记录后的完整K线观察。';
  }
}
export async function readCompression({api,asset,product,cutoff,prices,signal,current}){
  const result=blank(),state={asset,product,data:{generated_at:cutoff,prices}};
  const live=()=>!signal.aborted&&current();
  if(!cutoff||!live())return result;
  const four=native(state,'4h'),day=native(state,'1d');
  const diagnostic=async()=>{
    if(!four)return;
    try{
      const value=await api(`/research/compression/${asset}`,{signal,params:{product,as_of:cutoff,four_hour_snapshot_id:four.snapshot_id,...(day?{day_snapshot_id:day.snapshot_id}:{}),window_days:14},force:false,ttl:3600});
      if(!live())return;
      if(macroMicros(value?.as_of)!==macroMicros(cutoff)||!matchesCompressionPrices(value,state))throw Error('Compression binding mismatch');
      result.value=value;
    }catch(error){if(live()&&error?.name!=='AbortError')result.error=true;}
  };
  const episode=async(tf,key)=>{
    const root=native(state,tf);if(!root)return;
    try{
      const page=await api('/research/compression-episodes',{signal,params:{asset,product,timeframe:tf,as_of:cutoff,limit:1},retry:0});
      if(!live())return;
      if(macroMicros(page?.as_of)!==macroMicros(cutoff)||!Array.isArray(page.episodes)||page.episodes.length>1)throw Error('Compression observation list mismatch');
      const e=page.episodes[0];if(!e)return;
      if(e.request?.asset!==asset||e.request.product!==product||e.request.timeframe!==tf||!/^research-compression-episode:[0-9a-f]{64}$/.test(e.episode_id)||macroMicros(e.recorded_at)===null||macroMicros(e.recorded_at)>macroMicros(cutoff))throw Error('Compression observation scope mismatch');
      const value=await api(`/research/compression-episodes/${encodeURIComponent(e.episode_id)}/evolution`,{signal,params:{as_of:cutoff,current_snapshot_id:root.snapshot_id},retry:0});
      if(!live())return;
      if(value?.episode?.episode_id!==e.episode_id||macroMicros(value.as_of)!==macroMicros(cutoff)||!matchesCompressionEpisode(value,state,tf))throw Error('Compression observation binding mismatch');
      result.episodes[key]=value;
    }catch(error){if(live()&&error?.name!=='AbortError')result.episodeErrors[key]=true;}
  };
  await Promise.allSettled([diagnostic(),...slots.map(([tf,key])=>episode(tf,key))]);
  return live()?result:blank();
}
