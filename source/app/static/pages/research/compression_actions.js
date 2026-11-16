// An explicit observation is separate from the reading until a real server
// cutoff refresh has crossed its writer acceptance clock. Never edit clocks.
import { macroMicros, macroCompare } from "./macro_release_context.js";
import { matchesCompressionPrices } from "./compression_context.js";

const scope=s=>`${s.asset}:${s.product}:${s.timeframe}`;
export function compressionCandidate(state){
  const value=state.compression;
  if(state.priceReadError||state.compressionError||!matchesCompressionPrices(value,state)||macroMicros(value.as_of)!==macroMicros(state.data?.generated_at))return null;
  const frame=state.timeframe==='1d'?value.daily:value.four_hour;
  const width=frame?.features?.find(f=>f.name==='range_width');
  return frame&&width?.reference?.status==='ready'&&macroCompare(width.reference.midrank,'0.2')<=0&&macroCompare(frame.high,frame.low)>0?frame:null;
}
export function createCompressionRecorder({getState,api,refreshWorkbench,reloadDetails,render}){
  let request=null,generation=0;
  const cancel=()=>{++generation;request?.abort();request=null;getState().compressionRecording=false;};
  async function record(){
    const state=getState(),frame=compressionCandidate(state);
    if(!state.active||state.compressionRecording||!frame)return;
    const key=scope(state),seq=++generation;request=new AbortController();const signal=request.signal;let acknowledged=false;
    const live=()=>!signal.aborted&&seq===generation&&getState().active&&scope(getState())===key;
    state.compressionRecording=true;state.compressionRecordMessage='正在记录此版本箱体，边界与观察期限将固定。';render();
    try{
      const receipt=await api('/research/compression-episodes',{method:'POST',signal,retry:0,body:{asset:state.asset,product:state.product,timeframe:state.timeframe,snapshot_id:frame.snapshot_id,as_of:state.data.generated_at,terms:{window_days:frame.window_days,confirmation_closes:2,expiry_bars:12}}});
      if(!live())return;
      const e=receipt?.episode;
      if(!e||e.request?.asset!==state.asset||e.request.product!==state.product||e.request.timeframe!==state.timeframe||e.request.snapshot_id!==frame.snapshot_id||macroCompare(e.lower,frame.low)!==0||macroCompare(e.upper,frame.high)!==0||macroMicros(e.recorded_at)===null||!/^research-compression-episode:[0-9a-f]{64}$/.test(e.episode_id))throw Error('Compression receipt mismatch');
      // Keep acknowledgement separate even if refreshing/refetching fails.
      state.compressionReceipt=receipt;acknowledged=true;state.compressionRecordMessage='箱体已记录，正在刷新研究截止与绑定依据。';render();
      const refreshed=await refreshWorkbench();
      if(!live())return;
      if(!refreshed||macroMicros(getState().data?.generated_at)===null||macroMicros(getState().data.generated_at)<macroMicros(e.recorded_at))throw Error('Compression cutoff refresh incomplete');
      await reloadDetails();
      if(!live())return;
      const slot=state.timeframe==='1d'?'daily':'fourHour';
      state.compressionRecordMessage=getState().compressionEpisodes?.[slot]?.episode?.episode_id===e.episode_id
        ?'箱体已记录并纳入刷新后的判断；仅从实际记录后的完整K线观察。'
        :'箱体已记录；当前观察读取未确认，回执保留，系统将自动重读。';
    }catch(error){
      if(live()&&error?.name!=='AbortError')state.compressionRecordMessage=acknowledged
        ?'箱体已记录，研究截止或绑定观察尚未刷新成功；保留回执，未写入旧判断。'
        :error?.status===403||error?.message?.includes('insufficient role')?'当前角色没有记录权限；诊断和已记录观察仍可读取。'
        :'记录回执未确认；可重试此版本箱体，服务端按同根与参数幂等。';
    }finally{if(live()){state.compressionRecording=false;request=null;render();}}
  }
  return {record,cancel};
}
