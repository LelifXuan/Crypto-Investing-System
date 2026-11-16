// Common price-pair evidence is descriptive and contributes no direction vote.
import { macroMicros, macroNumber, macroCompare } from "./macro_release_context.js";

const PRICE=/^research-price:[0-9a-f]{64}$/,HASH=/^[0-9a-f]{64}$/;
const ATTEMPT=/^research-attempt:[0-9a-f]{32}$/,FACT=/^research:[0-9a-f]{64}$/;
const PAIR=/^research-participation-pair:[0-9a-f]{64}$/;
const period=tf=>tf==='4h'?'4H':'日线';
const unit=value=>value==='contracts'?'张':value;
const sameTime=(a,b)=>macroMicros(a)!==null&&macroMicros(a)===macroMicros(b);
const utc=value=>new Date(value).toISOString().slice(0,16).replace('T',' ')+' UTC';
const signed=value=>(macroCompare(value,'0')>0?'+':'')+macroNumber(value);
const distinct=values=>[...new Set(values)];
const view=(state,tf)=>state.data?.prices?.find(p=>p.series?.asset===state.asset&&p.series?.product===state.product&&p.series?.timeframe===tf)?.snapshot;
const names=['obv','spot_cvd','swap_cvd'];
const kinds={regular_bullish:'常规底背离',regular_bearish:'常规顶背离',hidden_bullish:'隐性底背离',hidden_bearish:'隐性顶背离',none:'未形成严格背离'};
const labels={obv:'OBV',spot_cvd:'现货CVD',swap_cvd:'合约CVD'};
const sourceLabel={spot:'现货CVD',swap:'合约CVD',oi:'数量OI'};
function kind(role,a,b,delta){
  const p=macroCompare(b,a),d=macroCompare(delta,'0');
  if(p===null||d===null)return 'none';
  return role==='support'?(p<0&&d>0?'regular_bullish':p>0&&d<0?'hidden_bullish':'none')
    :(p>0&&d<0?'regular_bearish':p<0&&d>0?'hidden_bearish':'none');
}
function sourceOK(reference,asset,key,asOf){
  const s=reference?.source;if(!s||!HASH.test(reference.input_hash)||s.kind!==key
    ||![`coinglass:${asset}:flow`,`coinglass:${asset}:participation:${key}`].includes(s.source_key)
    ||!['ready','stale','source_unavailable','not_observed'].includes(s.availability))return false;
  if(s.latest_attempt_id!==null&&!ATTEMPT.test(s.latest_attempt_id))return false;
  if(['ready','stale'].includes(s.availability))return ATTEMPT.test(s.attempt_id)&&HASH.test(s.source_document)
    &&macroMicros(s.published_at)!==null&&macroMicros(s.published_at)<=macroMicros(asOf)
    &&macroMicros(s.checked_at)!==null&&macroMicros(s.checked_at)<=macroMicros(s.published_at)
    &&['archived_request_verified','published_source_claim_not_archived_request'].includes(s.scope_basis)
    &&(s.scope_basis!=='archived_request_verified'||HASH.test(s.request_document));
  return s.attempt_id===null&&s.published_at===null;
}
function frameOK(frame,snapshot,context){
  const a=snapshot?.analysis;if(!frame||!a||frame.formula_version!=='participation-common-price-pairs-v1'
    ||!PRICE.test(frame.snapshot_id)||frame.snapshot_id!==snapshot.snapshot_id||frame.input_hash!==a.input_hash
    ||frame.history_document!==snapshot.history_document||!['asset','product','timeframe','provider','quote','bar_timezone'].every(k=>frame.series?.[k]===a.series?.[k])
    ||frame.first_open_ms!==a.first_open_ms||frame.event_time_ms!==a.event_time_ms||frame.closed_bars!==a.closed_bars
    ||!sameTime(frame.source_available_at,a.available_at)||!sameTime(frame.source_published_at,snapshot.published_at)
    ||macroMicros(snapshot.published_at)>macroMicros(context.as_of)||frame.limit!==12||frame.expiry_bars!==12
    ||!['ready','history_gapped','unsupported_profile','unsupported_precision'].includes(frame.status)
    ||!Array.isArray(frame.pairs)||frame.pairs.length>12||!Number.isSafeInteger(frame.checked_pairs)
    ||frame.checked_pairs!==frame.omitted_older_pairs+frame.pairs.length)return false;
  if(frame.status!=='ready')return frame.pairs.length===0&&frame.checked_pairs===0;
  const duration=a.series.timeframe==='4h'?14400000:86400000;
  return new Set(frame.pairs.map(p=>p?.pair_id)).size===frame.pairs.length&&frame.pairs.every(p=>{
    if(!PAIR.test(p.pair_id)||!['support','resistance'].includes(p.first?.role)||p.first.role!==p.second?.role
      ||p.neckline?.role===p.first.role||!(p.first.index<p.neckline.index&&p.neckline.index<p.second.index)
      ||![p.first,p.second,p.neckline].every(x=>Number.isSafeInteger(x.index)&&x.index>=0&&x.index<a.closed_bars
        &&x.open_ms===a.first_open_ms+x.index*duration&&macroCompare(x.price,'0')>0
        &&(x.confirmed_at_ms===null||x.confirmed_at_ms===x.open_ms+3*duration&&x.confirmed_at_ms<=a.event_time_ms))
      ||!Array.isArray(p.metrics)||p.metrics.map(m=>m?.name).join(',')!==names.join(',')
      ||!['candidate','watching','price_confirmed','invalidated','expired'].includes(p.lifecycle)
      ||!p.quantity_oi||!['endpoints_observed','coverage_missing','unsupported_precision','not_native_timeframe'].includes(p.quantity_oi.status))return false;
    if(p.first.confirmed_at_ms===null||p.neckline.confirmed_at_ms===null)return false;
    if(p.lifecycle==='candidate'?(p.second.confirmed_at_ms!==null||p.formed_close_ms!==null
      ||![1,2].includes(p.pending_right_bars)||p.pending_right_bars!==p.second.index+3-a.closed_bars
      ||[p.confirmation_close_ms,p.invalidation_close_ms,p.expiry_close_ms].some(v=>v!==null))
      :(p.formed_close_ms===null||p.formed_close_ms!==p.second.confirmed_at_ms||p.pending_right_bars!==0||p.expiry_close_ms!==p.formed_close_ms+12*duration))return false;
    if(p.lifecycle==='price_confirmed'&&p.confirmation_close_ms===null
      ||(p.invalidation_close_ms!==null)!==(p.lifecycle==='invalidated')
      ||[p.confirmation_close_ms,p.invalidation_close_ms].some(v=>v!==null
        &&(!Number.isSafeInteger(v)||v<p.formed_close_ms||v>Math.min(a.event_time_ms,p.expiry_close_ms)||v%duration!==0))
      ||p.lifecycle==='watching'&&p.confirmation_close_ms!==null
      ||p.lifecycle==='expired'&&a.event_time_ms<p.expiry_close_ms)return false;
    const quantity=p.quantity_oi;
    if(quantity.unit!==a.series.asset||quantity.relation_to_price!==(a.series.product==='SWAP'?'same_market':'cross_market_context'))return false;
    if(a.series.timeframe!=='4h'&&quantity.status!=='not_native_timeframe')return false;
    if(quantity.status==='endpoints_observed'){
      const oi=context.oi.source,clock=macroMicros(oi.published_at),priceClock=macroMicros(snapshot.published_at);
      if(clock===null||![quantity.first_quantity,quantity.second_quantity,quantity.change].every(v=>typeof v==='string'&&macroCompare(v,'0')!==null)
        ||macroCompare(quantity.first_quantity,'0')<0||macroCompare(quantity.second_quantity,'0')<0
        ||(quantity.percent_change===null)!==(macroCompare(quantity.first_quantity,'0')===0)
        ||macroMicros(quantity.knowledge_floor_at)!==(clock>priceClock?clock:priceClock))return false;
    }
    return p.metrics.every(m=>{
      if(!['observed','coverage_missing','unsupported_precision','not_native_timeframe'].includes(m.status))return false;
      const native=m.name==='obv',source=native?null:context[m.name==='spot_cvd'?'spot':'swap'].source;
      const relation=native||(m.name==='spot_cvd')===(a.series.product==='SPOT')?'same_market':'cross_market_context';
      if(m.relation_to_price!==relation||m.unit!==(native?(a.series.product==='SPOT'?a.series.asset:'contracts'):'provider_USD_not_USDT'))return false;
      if(!native&&a.series.timeframe!=='4h')return m.status==='not_native_timeframe'&&m.raw_change===null&&m.actual_buckets===0;
      if(m.required_buckets!==p.second.index-p.first.index+1||!Number.isSafeInteger(m.actual_buckets)||m.actual_buckets<0||m.actual_buckets>m.required_buckets)return false;
      if(m.status!=='observed')return m.raw_change===null&&m.kind==='none';
      const floor=native?macroMicros(snapshot.published_at):macroMicros(source.published_at);
      const expected=floor===null?null:floor>macroMicros(snapshot.published_at)?floor:macroMicros(snapshot.published_at);
      return expected!==null&&m.actual_buckets===m.required_buckets&&typeof m.raw_change==='string'
        &&macroCompare(m.raw_change,'0')!==null&&m.kind===kind(p.first.role,p.first.price,p.second.price,m.raw_change)
        &&HASH.test(m.range_hash)&&macroMicros(m.knowledge_floor_at)===expected;
    });
  });
}
export function matchesParticipationContext(value,state){
  try{
    const cutoff=macroMicros(state.data?.generated_at),at=macroMicros(value?.as_of);
    if(value?.schema_version!=='research-participation-comparison-context-v1'||value.asset!==state.asset||value.product!==state.product
      ||cutoff===null||at===null||at>cutoff||!['spot','swap','oi'].every(k=>sourceOK(value[k],state.asset,k,value.as_of))
      ||!frameOK(value.four_hour,view(state,'4h'),value))return false;
    if(value.daily)return value.daily_status==='projected'&&frameOK(value.daily,view(state,'1d'),value)
      &&value.daily.event_time_ms<=value.four_hour.event_time_ms;
    return ['not_requested','not_known','after_four_hour_close','unreadable'].includes(value.daily_status);
  }catch{return false;}
}
function references(context){
  const result=[context.four_hour.snapshot_id,...(context.daily?[context.daily.snapshot_id]:[])];
  for(const key of ['spot','swap','oi']){
    const s=context[key].source;
    if(ATTEMPT.test(s.attempt_id))result.push(s.attempt_id);
    if(ATTEMPT.test(s.latest_attempt_id))result.push(s.latest_attempt_id);
    if(FACT.test(s.close_witness_fact_id))result.push(s.close_witness_fact_id);
  }
  return distinct(result);
}
function metricText(metric){
  const label=labels[metric.name];
  if(metric.status==='not_native_timeframe')return `${label}：未作日线替代。`;
  const coverage=`${metric.actual_buckets}/${metric.required_buckets}根`;
  if(metric.status==='coverage_missing')return `${label}：覆盖${coverage}，不跨缺口比较。`;
  if(metric.status==='unsupported_precision')return `${label}：精度不支持，本项不可比较。`;
  const scope=metric.relation_to_price==='cross_market_context'?'跨市场旁证':'同市场';
  const amount=metric.name==='obv'?`${signed(metric.raw_change)} ${unit(metric.unit)}`:`${signed(metric.raw_change)} USD（供应方金额口径）`;
  return `${label}：锚点间变化${amount}；${kinds[metric.kind]}；${scope}。`;
}
function oiText(value){
  if(value.status==='not_native_timeframe')return '数量OI：未作日线替代。';
  const coverage=`${value.actual_buckets}/${value.required_buckets}根`;
  if(value.status==='coverage_missing')return `数量OI：端点缺失，覆盖${coverage}。`;
  if(value.status==='unsupported_precision')return '数量OI：精度不支持，本项不可比较。';
  const percent=value.percent_change===null?'基数0，百分比—':`${signed(value.percent_change)}%`;
  return `数量OI：${macroNumber(value.first_quantity)}至${macroNumber(value.second_quantity)} ${value.unit}，变化${signed(value.change)} ${value.unit}（${percent}）；中间覆盖${coverage}，仅比较端点存量，不据此判断多空。`;
}
function pairReading(pair,tf){
  const label=pair.first.role==='support'?'低点':'高点',p=period(tf),boundary=pair.first.role==='support'?'中间高点':'中间低点';
  const lifecycle=pair.lifecycle==='candidate'?`价格摆动候选，还需${pair.pending_right_bars}根右侧完整K线。`
    :pair.lifecycle==='watching'?`价格摆动已确认，仍待收盘越过${boundary}${macroNumber(pair.neckline.price)}。`
    :pair.lifecycle==='price_confirmed'?`归档价格于${utc(pair.confirmation_close_ms)}收盘越过${boundary}${macroNumber(pair.neckline.price)}。`
    :pair.lifecycle==='invalidated'?`归档价格于${utc(pair.invalidation_close_ms)}收盘越过第二${label}${macroNumber(pair.second.price)}，该观察已失效。`
    :`价格观察期限于${utc(pair.expiry_close_ms)}结束；到期不等于交易亏损。`;
  const clocks=pair.metrics.map(m=>macroMicros(m.knowledge_floor_at)).filter(v=>v!==null);
  const oi=macroMicros(pair.quantity_oi.knowledge_floor_at);if(oi!==null)clocks.push(oi);
  const latest=clocks.reduce((a,b)=>a>b?a:b,0n);
  return {pairId:pair.pair_id,label:`${p}${label}配对`,anchorText:`${p}${label}锚点K线：${utc(pair.first.open_ms)} ${macroNumber(pair.first.price)}，至${utc(pair.second.open_ms)} ${macroNumber(pair.second.price)}。`,
    lifecycleText:lifecycle,obvText:metricText(pair.metrics[0]),spotText:metricText(pair.metrics[1]),swapText:metricText(pair.metrics[2]),oiText:oiText(pair.quantity_oi),
    clockText:latest?`指标按锚点K线收盘采样；所选比较资料不早于${utc(Number(latest/1000n))}。`:'指标按锚点K线收盘采样；比较资料时钟未齐备。'};
}
function blank(tf,error){return {status:'unknown',snapshotId:null,focus:`${period(tf)}量能配对：${error?'读取失败，暂不可比较':'来源未绑定，暂不可比较'}。`,pairs:[],noteText:'',references:[]};}
function periodReading(context,tf,state,refs){
  const frame=tf==='4h'?context.four_hour:context.daily;
  if(!frame)return blank(tf,state.participationError);
  const last=state.participationError||macroMicros(context.as_of)<macroMicros(state.data.generated_at),status=last?'last_known':'observed';
  const selected=['support','resistance'].map(role=>frame.pairs.filter(p=>p.first.role===role).at(-1)).filter(Boolean).sort((a,b)=>a.second.open_ms-b.second.open_ms);
  const pairs=selected.map(pair=>pairReading(pair,tf));
  const latest=selected.at(-1),short=latest?.metrics.filter(m=>tf==='4h'||m.name==='obv').map(m=>`${labels[m.name]}${m.status==='observed'?kinds[m.kind]:m.status==='coverage_missing'?'覆盖不足':m.status==='unsupported_precision'?'不可算':'未替代'}`).join('；');
  const reason=frame.status==='history_gapped'?'价格历史不连续':frame.status==='unsupported_profile'?'价格口径不支持':'价格精度不支持';
  return {status,snapshotId:frame.snapshot_id,pairs,
    focus:`${last?'上次核验 · ':''}${period(tf)}量能配对：${frame.status!=='ready'?reason+'，不作判别':latest?short+'（归档比较）':'未形成合格价格配对'}。`,
    noteText:`已核验${frame.checked_pairs}个合格价格配对，保留最近${frame.pairs.length}个，展示最近高、低点各一对；无背离也保留。`,references:refs};
}
function sourceText(context){return ['spot','swap','oi'].map(key=>{
  const s=context[key].source,label=sourceLabel[key];
  if(!['ready','stale'].includes(s.availability))return `${label}：${s.availability==='not_observed'?'尚未观察到来源':'来源暂不可用'}。`;
  const basis=s.scope_basis==='archived_request_verified'?'请求范围已绑定':'仅发布方范围声明';
  return `${label}：${basis}；核验${utc(s.checked_at)}；归档发布${utc(s.published_at)}${s.availability==='stale'?'；过期或回退归档':''}${s.read_fallback?'；最新读取采用有效旧档':''}。`;
}).join('');}
export function classifyParticipation(state){
  const context=matchesParticipationContext(state.participation,state)?state.participation:null;
  const refs=context?references(context):[],fourHour=context?periodReading(context,'4h',state,refs):blank('4h',state.participationError);
  const daily=context?periodReading(context,'1d',state,refs):blank('1d',state.participationError);
  const sources=context?sourceText(context):'主动成交与数量OI的来源、覆盖和时钟尚未绑定。';
  const note='量能比较使用原始区间增量，不相减已舍入累计值；价格与成交证据不重复计票。归档发布不是最早首知，也不是过去已发出的交易信号；严格背离不表示统计显著性或未来收益。';
  const texts=[fourHour.focus,...fourHour.pairs.flatMap(p=>[p.anchorText,p.lifecycleText,p.obvText,p.spotText,p.swapText,p.oiText,p.clockText]),daily.focus,...daily.pairs.flatMap(p=>[p.anchorText,p.lifecycleText,p.obvText,p.spotText,p.swapText,p.oiText,p.clockText]),sources,note];
  return {version:'research-participation-reading-v1',fourHour,daily,sourceText:sources,noteText:note,summary:texts.join(''),focus:state.timeframe==='1d'?daily.focus:fourHour.focus,references:refs};
}
