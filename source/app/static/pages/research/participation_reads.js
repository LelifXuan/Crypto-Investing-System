// Read-only projections share the detail generation and AbortController.
import { macroMicros, macroCompare } from "./macro_release_context.js";
import { matchesParticipationContext } from "./participation_context.js";

const HASH=/^[0-9a-f]{64}$/,ATTEMPT=/^research-attempt:[0-9a-f]{32}$/;
const decimal=v=>typeof v==='string'&&v.length<=400&&/^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(v)&&Number.isFinite(Number(v));
const root=(state,tf)=>state.data?.prices?.find(p=>p.series?.asset===state.asset&&p.series?.product===state.product&&p.series?.timeframe===tf)?.snapshot;
const sameClock=(a,b)=>macroMicros(a)!==null&&macroMicros(a)===macroMicros(b);
const blank=()=>({value:null,error:false,trace:null,traceError:false});
function priceFrame(frame,snapshot){
  const a=snapshot?.analysis;
  return Boolean(a&&frame&&frame.snapshot_id===snapshot.snapshot_id&&frame.input_hash===a.input_hash
    &&frame.history_document===snapshot.history_document&&frame.closed_bars===a.closed_bars
    &&frame.event_time_ms===a.event_time_ms&&sameClock(frame.source_published_at,snapshot.published_at)
    &&frame.limit===480&&['asset','product','timeframe','provider','quote','bar_timezone'].every(k=>frame.series?.[k]===a.series?.[k]));
}
function obvOK(frame,snapshot){
  if(!priceFrame(frame,snapshot)||frame.version!=='obv-first-close-zero-decimal64-v1'
    ||frame.unit!==(frame.series.product==='SPOT'?frame.series.asset:'contracts')
    ||!['ready','history_gapped','unsupported_profile','unsupported_precision'].includes(frame.status)
    ||!Array.isArray(frame.points))return false;
  if(frame.status!=='ready')return frame.points.length===0;
  const duration=frame.series.timeframe==='4h'?14400000:86400000,n=Math.min(480,frame.closed_bars);
  return frame.points.length===n&&frame.points.every((p,i)=>p.close_ms===frame.event_time_ms-(n-1-i)*duration
    &&decimal(p.value)&&(p.delta===null||decimal(p.delta)));
}
function flowOK(frame,snapshot,kind,asOf){
  if(!priceFrame(frame,snapshot)||!sameClock(frame.as_of,asOf)||!HASH.test(frame.participation_input_hash)
    ||!['ready','partial_coverage','coverage_missing','unsupported_precision'].includes(frame.status)
    ||!Array.isArray(frame.points)||frame.points.length>480||!Number.isSafeInteger(frame.actual_buckets)
    ||frame.expected_buckets!==Math.min(480,frame.closed_bars)||frame.missing_buckets!==frame.expected_buckets-frame.actual_buckets
    ||frame.requested_start_open_ms!==frame.event_time_ms-frame.expected_buckets*14400000)return false;
  const s=frame.source,published=macroMicros(s?.published_at),at=macroMicros(asOf);
  if(s?.kind!==kind||![`coinglass:${frame.series.asset}:flow`,`coinglass:${frame.series.asset}:participation:${kind}`].includes(s.source_key)
    ||!['ready','stale','not_observed','source_unavailable'].includes(s.availability))return false;
  if(['ready','stale'].includes(s.availability)?(!ATTEMPT.test(s.attempt_id)||!HASH.test(s.source_document)||published===null||published>at):s.attempt_id!==null)return false;
  if(frame.status==='unsupported_precision')return frame.points.length===0;
  if(frame.points.length!==frame.actual_buckets||frame.status!==(frame.missing_buckets?(frame.actual_buckets?'partial_coverage':'coverage_missing'):'ready'))return false;
  let previous=frame.requested_start_open_ms;
  if(!frame.points.every(p=>{
    if(!Number.isSafeInteger(p.close_ms)||p.close_ms%14400000||p.close_ms<=previous||p.close_ms>frame.event_time_ms)return false;
    previous=p.close_ms;
    return kind==='oi'?decimal(p.quantity)&&macroCompare(p.quantity,'0')>=0:decimal(p.value)&&decimal(p.delta)&&/^research-cvd-segment:[0-9a-f]{64}$/.test(p.segment_id);
  }))return false;
  if(kind==='oi')return frame.version==='reported-quantity-oi-4h-decimal64-v1'&&frame.unit===frame.series.asset&&frame.oi_product==='SWAP'
    &&frame.relation_to_price===(frame.series.product==='SWAP'?'same_market':'cross_market_context');
  return frame.version==='reported-taker-cvd-segments-decimal64-v1'&&frame.unit==='provider_USD_not_USDT'
    &&frame.flow_product===(kind==='spot'?'SPOT':'SWAP')
    &&frame.relation_to_price===((kind==='spot')===(frame.series.product==='SPOT')?'same_market':'cross_market_context');
}
export function matchesParticipationTrace(value,state){
  try{
    const at=macroMicros(value?.as_of),cutoff=macroMicros(state.data?.generated_at),four=root(state,'4h');
    return Boolean(value?.version==='research-participation-v1'&&value.asset===state.asset&&value.product===state.product
      &&at!==null&&cutoff!==null&&at<=cutoff&&obvOK(value.four_hour,four)
      &&['spot','swap','oi'].every(k=>flowOK(value[k==='oi'?'quantity_oi':`${k}_cvd`],four,k,value.as_of))
      &&(value.daily?value.daily_status==='projected'&&obvOK(value.daily,root(state,'1d'))&&value.daily.event_time_ms<=value.four_hour.event_time_ms
        :['not_requested','not_known','after_four_hour_close','unreadable'].includes(value.daily_status)));
  }catch{return false;}
}
export function resetParticipation(state){Object.assign(state,{participation:null,participationError:false,participationTrace:null,participationTraceError:false,participationBinding:null});}
export function pruneParticipation(state){
  const binding=`${state.asset}:${state.product}:${root(state,'4h')?.snapshot_id||''}:${root(state,'1d')?.snapshot_id||''}`;
  if(state.participationBinding&&state.participationBinding!==binding)resetParticipation(state);
  state.participationBinding=binding;
  if(state.participation&&!matchesParticipationContext(state.participation,state)){state.participation=null;state.participationError=false;}
  if(state.participationTrace&&!matchesParticipationTrace(state.participationTrace,state)){state.participationTrace=null;state.participationTraceError=false;}
}
export function applyParticipationRead(state,result){
  pruneParticipation(state);
  if(result?.value&&matchesParticipationContext(result.value,state)){state.participation=result.value;state.participationError=false;}
  else state.participationError=Boolean(result?.error);
  if(result?.trace&&matchesParticipationTrace(result.trace,state)){state.participationTrace=result.trace;state.participationTraceError=false;}
  else state.participationTraceError=Boolean(result?.traceError);
}
export async function readParticipation({api,asset,product,cutoff,prices,signal,current}){
  const result=blank(),state={asset,product,data:{generated_at:cutoff,prices}},four=root(state,'4h'),day=root(state,'1d');
  const live=()=>!signal.aborted&&current();
  if(!four||!cutoff||!live())return result;
  const params={product,as_of:cutoff,four_hour_snapshot_id:four.snapshot_id,...(day?{day_snapshot_id:day.snapshot_id}:{})};
  const read=async(trace)=>{
    try{
      const value=await api(`/research/${trace?'participation':'participation-comparisons'}/${asset}`,{signal,params:{...params,limit:trace?480:12,...(trace?{}:{expiry_bars:12})},force:false,ttl:3600});
      if(!live())return;
      if(!sameClock(value?.as_of,cutoff)||!(trace?matchesParticipationTrace(value,state):matchesParticipationContext(value,state)))throw Error('Participation binding mismatch');
      result[trace?'trace':'value']=value;
    }catch(error){if(live()&&error?.name!=='AbortError')result[trace?'traceError':'error']=true;}
  };
  await Promise.allSettled([read(false),read(true)]);
  return live()?result:blank();
}
