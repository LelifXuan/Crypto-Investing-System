// Pure diagnostic interpretation. Price-family observations add no direction vote.
import { macroMicros, macroNumber, macroCompare } from "./macro_release_context.js";

const PRICE=/^research-price:[0-9a-f]{64}$/,EPISODE=/^research-compression-episode:[0-9a-f]{64}$/;
const names=['range_width','rv','mean_relative_tr','natr14','bbw20','path_efficiency','volume','quote_volume'];
const period=tf=>tf==='4h'?'4H':'日线';
const distinct=values=>[...new Set(values)];
const sameSeries=(a,b)=>['asset','product','timeframe','provider','quote','bar_timezone'].every(k=>a?.[k]===b?.[k]);
const sameTime=(a,b)=>macroMicros(a)!==null&&macroMicros(a)===macroMicros(b);
const utc=value=>new Date(value).toISOString().slice(0,16).replace('T',' ')+' UTC';
const view=(state,tf)=>state.data?.prices?.find(p=>p.series?.asset===state.asset&&p.series?.product===state.product&&p.series?.timeframe===tf);
const nonnegative=v=>typeof v==='string'&&macroCompare(v,'0')!==null&&macroCompare(v,'0')>=0;
export function compressionPercent(value){
  if(typeof value!=='string')return '—';
  const m=/^([+-]?)(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d{1,4}))?$/.exec(value);
  return m?macroNumber(`${m[1]}${m[2]}${m[3]?'.'+m[3]:''}e${Number(m[4]||0)+2}`)+'%':'—';
}
const percentile=f=>f?.reference?.midrank===null||f?.reference?.midrank===undefined?'—':compressionPercent(f.reference.midrank).replace(/%$/,'');
const ranked=f=>f.reference.status==='ready'?`历史P${percentile(f)}（${f.reference.actual}/${f.reference.expected}窗）`
  :f.reference.midrank!==null?`参照不足，暂存P${percentile(f)}（${f.reference.actual}/${f.reference.expected}窗）`:`参照—（${f.reference.actual}/${f.reference.expected}窗）`;
const shortRank=f=>f.reference.status==='ready'?`P${percentile(f)}`:`参照${f.reference.actual}/${f.reference.expected}`;
const low=f=>f.reference.status==='ready'&&macroCompare(f.reference.midrank,'0.2')<=0;
const unit=value=>value==='contracts'?'张':value;

function featureOK(f){
  if(!f||!names.includes(f.name)||!['ready','insufficient_window','zero_denominator'].includes(f.status)
    ||(f.status==='ready')!==nonnegative(f.value))return false;
  const r=f.reference;
  return r&&['ready','partial_reference','no_reference','current_unavailable'].includes(r.status)
    &&Number.isSafeInteger(r.actual)&&Number.isSafeInteger(r.expected)&&r.actual>=0&&r.actual<=r.expected
    &&r.expected>=365&&(r.status!=='ready'||r.actual===r.expected)
    &&(['ready','partial_reference'].includes(r.status)===(r.midrank!==null))
    &&(r.midrank===null||nonnegative(r.midrank)&&macroCompare(r.midrank,'1')<=0);
}
export function matchesCompressionFrame(frame,snapshot,asOf,{endClose=null}={}){
  const a=snapshot?.analysis,at=macroMicros(asOf);
  if(!frame||!a||at===null||frame.formula_version!=='research-compression-v1'||!PRICE.test(frame.snapshot_id)
    ||frame.snapshot_id!==snapshot.snapshot_id||frame.input_hash!==a.input_hash||frame.history_document!==snapshot.history_document
    ||!sameSeries(frame.series,a.series)||!sameTime(frame.as_of,asOf)
    ||!sameTime(frame.source_available_at,a.available_at)||!sameTime(frame.source_published_at,snapshot.published_at)
    ||macroMicros(frame.source_available_at)>at||macroMicros(frame.source_published_at)>at
    ||frame.source_close_ms!==a.event_time_ms||frame.canonical_first_open_ms!==a.first_open_ms
    ||frame.end_close_ms!==(endClose??a.event_time_ms)||![7,14,28].includes(frame.window_days)
    ||!Array.isArray(frame.features)||frame.features.map(f=>f?.name).join(',')!==names.join(',')||!frame.features.every(featureOK)
    ||!Array.isArray(frame.volume_baselines)||frame.volume_baselines.map(v=>v?.name).join(',')!=='volume,quote_volume')return false;
  const duration=frame.series.timeframe==='4h'?14400000:86400000;
  return frame.required_bars===frame.window_days*86400000/duration
    &&macroCompare(frame.low,'0')>0&&macroCompare(frame.low,frame.last_close)<=0&&macroCompare(frame.last_close,frame.high)<=0
    &&frame.features.every(f=>f.reference.expected===365*86400000/duration)
    &&frame.natr_seed_bars===(frame.end_close_ms-a.first_open_ms)/duration
    &&frame.end_close_ms<=a.event_time_ms&&BigInt(frame.end_close_ms)*1000n<=at;
}
export function matchesCompressionPrices(value,state){
  try{
    const cutoff=macroMicros(state.data?.generated_at),at=macroMicros(value?.as_of);
    if(value?.schema_version!=='research-compression-context-v1'||value.asset!==state.asset||value.product!==state.product
      ||cutoff===null||at===null||at>cutoff||!matchesCompressionFrame(value.four_hour,view(state,'4h')?.snapshot,value.as_of))return false;
    const day=view(state,'1d')?.snapshot;
    if(value.day_snapshot_id!==(day?.snapshot_id??null))return false;
    if(value.daily){
      if(!matchesCompressionFrame(value.daily,day,value.as_of)||value.daily.window_days!==value.four_hour.window_days)return false;
    }
    if(value.daily_status==='projected')return Boolean(value.daily&&value.aligned_four_hour
      &&matchesCompressionFrame(value.aligned_four_hour,view(state,'4h')?.snapshot,value.as_of,{endClose:value.daily.end_close_ms})
      &&value.aligned_four_hour.window_days===value.four_hour.window_days);
    return ['alignment_unavailable','not_requested','not_known','after_four_hour_close','unreadable'].includes(value.daily_status)
      &&!value.aligned_four_hour&&((value.daily_status==='alignment_unavailable')===Boolean(value.daily));
  }catch{return false;}
}
export function matchesCompressionEpisode(value,state,tf){
  try{
    const p=view(state,tf)?.snapshot,a=p?.analysis,e=value?.episode,f=e?.formation;
    const at=macroMicros(value?.as_of),cutoff=macroMicros(state.data?.generated_at),recorded=macroMicros(e?.recorded_at);
    if(!p||value?.schema_version!=='research-compression-episode-evolution-v1'||!EPISODE.test(e?.episode_id)
      ||at===null||cutoff===null||recorded===null||recorded>at||at>cutoff||!sameSeries(f?.series,a.series)
      ||e.request?.asset!==state.asset||e.request.product!==state.product||e.request.timeframe!==tf
      ||e.request.snapshot_id!==f.snapshot_id||!PRICE.test(f.snapshot_id)||!sameTime(e.request.as_of,f.as_of)
      ||macroMicros(f.as_of)===null||macroMicros(f.as_of)>recorded||macroCompare(e.lower,'0')<=0||macroCompare(e.lower,f.low)!==0||macroCompare(e.upper,f.high)!==0
      ||macroCompare(e.lower,e.upper)>=0||value.current_snapshot_id!==p.snapshot_id||value.current_input_hash!==a.input_hash
      ||value.current_history_document!==p.history_document||value.current_source_close_ms!==a.event_time_ms
      ||!sameTime(value.current_source_available_at,a.available_at)||!sameTime(value.current_source_published_at,p.published_at)
      ||macroMicros(value.current_source_available_at)>at||macroMicros(value.current_source_published_at)>at
      ||value.knowledge_basis!=='observed_box_with_archive_price_replay'
      ||!['ready','awaiting_prices','partial_coverage','coverage_missing','input_revised'].includes(value.status)
      ||!['active','expired'].includes(value.time_status)||!Array.isArray(value.observations)||value.observations.length>120)return false;
    const d=BigInt(tf==='4h'?14400000:86400000),start=Number((recorded+d*1000n-1n)/(d*1000n)*d);
    return e.activation_open_ms===start&&e.expiry_close_ms===start+e.request.terms.expiry_bars*Number(d)
      &&value.observations.every((r,i)=>r.open_ms===start+i*Number(d)&&macroCompare(r.low,'0')>0&&nonnegative(r.close)&&nonnegative(r.high)&&nonnegative(r.low)
        &&macroCompare(r.low,r.close)<=0&&macroCompare(r.close,r.high)<=0&&Array.isArray(r.markers)&&new Set(r.markers).size===r.markers.length);
  }catch{return false;}
}
function blank(tf,error=false){return {status:'unknown',snapshotId:null,regime:'unknown',
  widthText:`${period(tf)}压缩观测：来源未绑定，不能判别。`,volatilityText:'',volumeText:'',durationText:'',
  episodeStatus:error?'unknown':'none',episodeId:null,episodeText:`${period(tf)}箱体：${error?'观察暂不可读':'未绑定已记录观察'}。`,
  focus:`${period(tf)}压缩观测—（来源未绑定）`,references:[]};}
function volumeText(frame,tf){
  return period(tf)+'等窗成交：'+frame.volume_baselines.map(v=>{
    const actual=`${v.actual_blocks}/${v.expected_blocks}个${frame.window_days}日块`;
    const baseline=v.median_total===null?`基线—（${actual}）`:`中位数${macroNumber(v.median_total)} ${unit(v.unit)}（${actual}）`;
    const ratio=v.ratio===null?(macroCompare(v.median_total,'0')===0?'基线0，比例—':'比例—'):`${macroNumber(v.ratio)}倍`;
    return `${v.name==='volume'?'原始量':'成交额'} ${macroNumber(v.current_total)} ${unit(v.unit)}，${baseline}，${ratio}`;
  }).join('；')+'；基线锚定当前窗口开始前，单位不合并。';
}
function runText(frame,tf){
  const label={range_width:'区间',rv:'RV',mean_relative_tr:'TR',natr14:'NATR14',bbw20:'BBW20'};
  const rows=frame.features.filter(f=>f.low_run).map(f=>`${label[f.name]} ${f.low_run.status!=='ready'?'参照—'
    :f.low_run.bars?`${f.low_run.left_censored?'至少':''}${f.low_run.bars}根${f.low_run.left_censored?'（前段不可判）':''}`:'当前不在P20'}`);
  return `${period(tf)}完整参照P20连续根数：${rows.join('、')}。收盘${utc(frame.end_close_ms)}；首次可知${utc(frame.source_available_at)}；核验${utc(frame.as_of)}。`;
}
function episodeText(value,tf){
  const e=value.episode,p=period(tf),states={inside:'箱内',outside_candidate:'外侧收盘候选',outside_confirmed:`满足${e.request.terms.confirmation_closes}根外侧收盘条件`};
  let action=value.status==='awaiting_prices'?'等待记录后的完整价格，未回填旧信号。'
    :value.status==='input_revised'?'重叠OHLCV已修订，价格事件—。'
    :value.status==='coverage_missing'?'形成或监测区间缺行情，价格事件—。'
    :`档案回放截至${utc(value.observed_through_close_ms)}，最近${states[value.observed_state]||'状态—'}。${value.status==='partial_coverage'?'其后已闭合行情缺失。':''}`;
  if(value.observations.length){
    const count=mark=>value.observations.filter(r=>r.markers.includes(mark)).length;
    action+=`已覆盖段内：外侧收盘起点${count('closed_breakout')}次、回箱${count('returned_to_box')}次、反向外侧${count('opposite_close')}次、触边外侧${count('retest_held')}次。`;
  }
  return `${p}固定箱体${macroNumber(e.lower)}至${macroNumber(e.upper)} USDT；形成价格截止${utc(e.formation.end_close_ms)}，记录${utc(e.recorded_at)}；监测从${utc(e.activation_open_ms)}，期限${utc(e.expiry_close_ms)}。${action}${value.time_status==='expired'?'观察期限已到。':'所存核验截止下期限尚未结束。'}`;
}
export function classifyCompression(state){
  const read=matchesCompressionPrices(state.compression,state)?state.compression:null;
  const rows={};
  for(const [tf,key,slot] of [['4h','fourHour','four_hour'],['1d','daily','daily']]){
    const row=blank(tf,Boolean(state.compressionEpisodeErrors?.[key]||state.compressionEpisodes?.[key])),f=read?.[slot],v=view(state,tf);
    if(f){
      const features=Object.fromEntries(f.features.map(x=>[x.name,x])),w=features.range_width,rv=features.rv,tr=features.mean_relative_tr;
      const old=Boolean(state.compressionError)||!sameTime(read.as_of,state.data.generated_at)||v.status!=='ready';
      row.status=old?'last_known':'observed';row.snapshotId=f.snapshot_id;
      row.regime=w.reference.status!=='ready'?'unknown':low(w)&&low(rv)&&low(tr)?'low_range_and_volatility'
        :low(w)&&tr.reference.status==='ready'&&!low(tr)?'low_range_tr_not_low':low(w)?'low_range_only':'other';
      const label={unknown:'历史参照不足',low_range_and_volatility:'区间与波动均处历史低位',
        low_range_tr_not_low:'区间收窄，柱内波动未同步处于低分位',low_range_only:'区间处于低分位，其他波动证据未一致',other:'区间未处于完整参照P20'}[row.regime];
      row.widthText=`${period(tf)}${f.window_days}日区间${macroNumber(f.low)}至${macroNumber(f.high)} USDT，宽度${compressionPercent(w.value)}，${ranked(w)}；${label}。`;
      row.volatilityText=`${period(tf)}同窗年化RV ${compressionPercent(rv.value)}（${ranked(rv)}），相对TR ${compressionPercent(tr.value)}（${ranked(tr)}）；原生NATR14 ${compressionPercent(features.natr14.value)}、BBW20 ${compressionPercent(features.bbw20.value)}（分别14/20根），收盘路径效率${compressionPercent(features.path_efficiency.value)}；NATR计算前缀${f.natr_seed_bars}根。`;
      row.volumeText=volumeText(f,tf);row.durationText=runText(f,tf);row.references.push(f.snapshot_id);
      const baseline=f.volume_baselines[0];
      row.focus=`${period(tf)}${f.window_days}日区间${compressionPercent(w.value)}（${shortRank(w)}）；RV ${shortRank(rv)} / TR ${shortRank(tr)}；等窗${unit(baseline.unit)}成交${baseline.ratio===null?'—':macroNumber(baseline.ratio)+'倍'}。`;
      if(old)for(const name of ['widthText','volatilityText','volumeText','durationText','focus'])row[name]='上次观测 · '+row[name];
    }
    const value=state.compressionEpisodes?.[key];
    if(matchesCompressionEpisode(value,state,tf)){
      const old=Boolean(state.compressionEpisodeErrors?.[key])||!sameTime(value.as_of,state.data.generated_at)||v.status!=='ready';
      row.episodeStatus=old?'last_known':'observed';row.episodeId=value.episode.episode_id;
      row.episodeText=(old?'上次观测 · ':'')+episodeText(value,tf);
      row.references.push(value.current_snapshot_id,value.episode.request.snapshot_id,value.episode.episode_id);
      if(!f)row.snapshotId=value.current_snapshot_id;
    }
    row.references=distinct(row.references);rows[key]=row;
  }
  let alignment='同截止对照：来源—，未跨截止拼接。';
  if(read?.daily_status==='projected'){
    const a=Object.fromEntries(read.aligned_four_hour.features.map(f=>[f.name,f])),d=Object.fromEntries(read.daily.features.map(f=>[f.name,f]));
    alignment=`同截止${utc(read.daily.end_close_ms)}：4H/日线同${read.daily.window_days}日窗，RV ${compressionPercent(a.rv.value)}/${compressionPercent(d.rv.value)}，TR ${compressionPercent(a.mean_relative_tr.value)}/${compressionPercent(d.mean_relative_tr.value)}；最新4H仍按自身收盘单列。`;
  }else if(read)alignment=`同截止对照：日线或对齐来源未完整（${read.daily_status}），未跨截止拼接。`;
  if(read&&[rows.fourHour.status,rows.daily.status].includes('last_known'))alignment='上次观测 · '+alignment;
  const summary=[...['fourHour','daily'].flatMap(k=>['widthText','volatilityText','volumeText','durationText','episodeText'].map(n=>rows[k][n])),alignment,
    '分位与持续根数来自档案前缀回算，不是未来扩张概率；日线与4H同属价格family，不叠加方向票；柱内顺序与交易收益未知。'].filter(Boolean).join(' ');
  return {version:'research-compression-reading-v1',...rows,alignmentText:alignment,summary,
    focus:rows[state.timeframe==='1d'?'daily':'fourHour'].focus,references:distinct([...rows.fourHour.references,...rows.daily.references])};
}
