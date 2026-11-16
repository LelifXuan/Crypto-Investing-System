// One publication-bound momentum family. No direction vote, order or probability.
import { macroMicros, macroCompare, macroNumber } from "./macro_release_context.js";
const active=new Set(['candidate','watching','price_confirmed']);
const labels={regular_bullish:'底背离',regular_bearish:'顶背离',hidden_bullish:'隐藏底背离',hidden_bearish:'隐藏顶背离',none:'—'};
const names={macd_dif:'DIF',macd_histogram:'柱值',rsi14:'RSI'};
const period=tf=>tf==='4h'?'4H':tf==='1w'?'周线':'日线';
const utc=ms=>ms===null?'—':new Date(ms).toISOString().slice(0,16).replace('T',' ')+' UTC';
const empty=()=>({status:'unknown',eventId:null,kind:'none',side:'unknown',stage:'none',holding:false,filtered:false,validation:null,invalidation:null,features:[],contacts:[],summary:'—',details:'—',references:[]});
const view=(state,tf)=>state.data?.prices?.find(p=>p.series?.asset===state.asset&&p.series?.product===state.product&&p.series?.timeframe===tf);
function bound(frame,p,cutoff){
  const s=p?.snapshot,a=s?.analysis,t=macroMicros(frame?.source_published_at);
  return s&&a&&frame&&frame.snapshot_id===s.snapshot_id&&frame.input_hash===a.input_hash&&frame.history_document===s.history_document
    &&frame.event_time_ms===a.event_time_ms&&frame.first_open_ms===a.first_open_ms
    &&['asset','product','timeframe','provider','quote','bar_timezone'].every(k=>frame.series?.[k]===a.series?.[k])
    &&t!==null&&t<=cutoff&&t===macroMicros(s.published_at)&&macroMicros(frame.source_available_at)===macroMicros(a.available_at);
}
function location(contact){return `${period(contact.source_series.timeframe)}${contact.label.replace('Fib retracement ','Fib回撤').replace('Fib extension ','Fib拓展')}`;}
function describe(frame,p,horizon,status){
  const result={...empty(),status,references:[frame.snapshot_id]};
  if(frame.status!=='ready'||!Array.isArray(frame.events))return empty();
  const item=frame.events.filter(e=>active.has(e.lifecycle)).sort((a,b)=>b.second.open_ms-a.second.open_ms)[0];
  if(!item)return result;
  const tf=frame.series.timeframe,bull=item.first.role==='support',side=bull?'long':'short';
  const features=item.metrics.filter(m=>m.kind!=='none').map(m=>`${names[m.name]}${labels[m.kind]}`);
  if(item.histogram.peak_kind!=='none')features.push(`柱峰${labels[item.histogram.peak_kind]}`);
  if(item.histogram.area_kind!=='none')features.push(`${item.histogram.second_wave.side==='negative'?'负':'正'}柱完整面积${item.histogram.area_relation==='smaller'?'收缩':'扩大'}`);
  const kind=item.metrics.find(m=>m.kind!=='none')?.kind||(item.histogram.peak_kind!=='none'?item.histogram.peak_kind:item.histogram.area_kind);
  const contacts=[...new Set([...item.contacts].sort((a,b)=>(a.source_series.timeframe==='1d'?0:1)-(b.source_series.timeframe==='1d'?0:1)).map(location))];
  const row=horizon?.rows?.find(r=>r.timeframe===tf),filtered=row?.filter===(bull?'no_long':'no_short');
  const primary=horizon?.primarySide||'unknown',main=horizon?.primaryTimeframe;
  let context='结构验证';
  if(primary!=='unknown')context=primary===side ? (kind.startsWith('hidden')?'顺主线延续观察':'顺主线回调减弱观察')
    :main!==tf?(bull?'空头主线中的反弹观察':'多头主线中的回调观察'):'主周期反向观察';
  const higher=(tf==='4h'?['1d','1w']:['1w']).map(t=>horizon?.rows?.find(r=>r.timeframe===t)).find(r=>r&&['up','down'].includes(r.direction));
  if(higher){
    const higherSide=higher.direction==='up'?'long':'short';
    context=higherSide!==side?`${period(higher.timeframe)}${higher.direction==='down'?'空头':'多头'}中的${period(tf)}${bull?'反弹':'回调'}观察`
      :kind.startsWith('hidden')?`顺${period(higher.timeframe)}方向的延续观察`:`${period(higher.timeframe)}波段内的回调减弱观察`;
  }
  if(item.metrics.every(m=>m.kind==='none')&&item.histogram.peak_kind==='none')context=(higher?period(higher.timeframe)+'波段内的':'')+'柱面积差异观察';
  const neck=item.neckline.price,invalid=item.second.price,comparison=macroCompare(p.snapshot.analysis.close,neck);
  const holding=comparison!==null&&(bull?comparison>0:comparison<0);
  const boundary=`${period(tf)}收盘${bull?'站上':'跌破'}${macroNumber(neck)}`;
  const stage=item.lifecycle==='candidate'?`锚点候选，仍需${item.pending_right_bars}根收盘确认`
    :item.lifecycle==='watching'?`等待${boundary}`:holding?`已越过验证位${macroNumber(neck)}`:`曾越过${macroNumber(neck)}，当前回到内侧`;
  const summary=`${status==='last_known'?'上次证据 · ':''}${period(tf)}：${features.join('、')}；${context}；${stage}${filtered?'；VEGAS仍过滤该方向':''}。`;
  const readings=item.metrics.map(m=>`${names[m.name]} ${macroNumber(m.first)}至${macroNumber(m.second)}（${labels[m.kind]}）`).join('；');
  const waves=item.histogram.area_kind==='none'?'完整面积—':`前波${item.histogram.first_wave.bars}根、面积${macroNumber(item.histogram.first_wave.area_abs)}、每根均值${macroNumber(item.histogram.first_wave.mean_abs)}；后波${item.histogram.second_wave.bars}根、面积${macroNumber(item.histogram.second_wave.area_abs)}、每根均值${macroNumber(item.histogram.second_wave.mean_abs)}`;
  const details=`${summary} ${contacts.length?'形成位置：'+contacts.slice(0,6).join('、')+(contacts.length>6?'等':'')+'。 ':''}验证位${macroNumber(neck)}，失效位${macroNumber(invalid)}。 配对读数：${readings}。 锚点确认${utc(item.formed_close_ms)}；首次价格验证${utc(item.confirmation_close_ms)}。 柱形比较截至锚点形成时；${waves}。`;
  return {...result,eventId:item.event_id,kind,side,stage:item.lifecycle,holding,filtered,validation:neck,invalidation:invalid,features,contacts,summary,details};
}
export function classifyDivergenceContext(state,horizon){
  const result={version:'research-divergence-reading-v1',fourHour:empty(),daily:empty(),summary:'',focus:'',references:[]};
  try{
    const read=state.divergences?.current,cutoff=macroMicros(state.data?.generated_at),asOf=macroMicros(read?.as_of);
    if(cutoff===null||asOf===null||asOf>cutoff||read.schema_version!=='research-divergence-context-v1'||read.asset!==state.asset||read.product!==state.product)return result;
    const four=view(state,'4h'),day=view(state,'1d');
    if(!bound(read.four_hour,four,asOf)||read.day_snapshot_id!==(day?.snapshot?.snapshot_id||null))return result;
    for(const [tf,key,frame] of [['4h','fourHour',read.four_hour],['1d','daily',read.daily]]){
      const p=view(state,tf);if(!bound(frame,p,asOf))continue;
      const stale=Boolean(state.priceReadError||state.divergenceErrors?.current)||asOf!==cutoff||p.status!=='ready';
      result[key]=describe(frame,p,horizon,stale?'last_known':'observed');
    }
    result.references=[...new Set([...result.fourHour.references,...result.daily.references])];
    result.summary=[result.fourHour,result.daily].filter(r=>r.summary!=='—').map(r=>r.details).join(' ');
    const selected=result[state.timeframe==='1d'?'daily':'fourHour'];
    result.focus=[...(state.timeframe==='4h'&&result.daily.summary!=='—'?[result.daily.summary]:[]),...(selected.summary==='—'?[]:[selected.summary])].join(' ');
  }catch{return {version:result.version,fourHour:empty(),daily:empty(),summary:'',focus:'',references:[]};}
  return result;
}

export function selectedDivergence(state){
  const reading=classifyDivergenceContext(state,null),row=reading[state.timeframe==='1d'?'daily':'fourHour'];
  const frame=state.divergences?.current?.[state.timeframe==='1d'?'daily':'four_hour'];
  return row.eventId?frame?.events?.find(e=>e.event_id===row.eventId)||null:null;
}
