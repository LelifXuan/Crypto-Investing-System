// Pure, versioned macro observations. No network, vote or permission change.
const factId=/^research:[0-9a-f]{64}$/, forecastId=/^research-forecast:[0-9a-f]{64}$/;
const priceId=/^research-price:[0-9a-f]{64}$/, importId=/^research-macro-import:[0-9a-f]{64}$/;
const attemptId=/^research-attempt:[0-9a-f]{32}$/, hash=/^[0-9a-f]{64}$/;
const kinds=new Set(['not_compared','same_cutoff','coverage_changed','same_evidence','release_observation_changed','release_input_revised','expectation_observation_changed','price_window_completed','price_window_input_revised']);
const classes=new Set(['unavailable','actual_only','forecast_only','above_selected_forecasts','below_selected_forecasts','mixed_components','in_line','stale']);
const pairStates=new Set(['paired','unavailable','actual_only','forecast_only','scope_mismatch','ambiguous_event','unproven_pre_release','conflicting_vintage','stale_actual','missing_forecast_value']);
const providers={investing_calendar:'Investing日历',forex_factory:'Forex Factory日历',reuters_survey:'Reuters调查报道'};
const pairLabels={unavailable:'—',actual_only:'预期—',forecast_only:'公布—',scope_mismatch:'口径不符',ambiguous_event:'参考月份待明确',unproven_pre_release:'缺少事前快照依据',conflicting_vintage:'同快照数值冲突',stale_actual:'上次公布版本',missing_forecast_value:'预期—'};
const fields=release=>[
  [`us_${release}_mom`,'总体环比',release==='cpi'?'all_items':'final_demand','mom','SA'],
  [`us_${release}_yoy`,'总体同比',release==='cpi'?'all_items':'final_demand','yoy','NSA'],
  [`us_core_${release}_mom`,'核心环比',release==='cpi'?'less_food_energy':'final_demand_less_food_energy','mom','SA'],
  [`us_core_${release}_yoy`,'核心同比',release==='cpi'?'less_food_energy':'final_demand_less_food_energy','yoy','NSA'],
];

export function macroMicros(value) {
  if(typeof value!=='string'||value.length>40)return null;
  const match=/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.(\d{1,6}))?(?:Z|[+-]\d\d:\d\d)$/.exec(value);
  const milliseconds=Date.parse(value);
  return match&&Number.isSafeInteger(milliseconds)?BigInt(milliseconds)*1000n+BigInt(((match[1]||'')+'000000').slice(3,6)):null;
}
const stamp=value=>Number.isSafeInteger(value)?BigInt(value)*1000n:null;
const known=(cutoff,...values)=>values.every(v=>v!==null&&v<=cutoff);
const sameTime=(a,b)=>macroMicros(a)!==null&&macroMicros(a)===macroMicros(b);
const utc=value=>macroMicros(value)!==null?new Date(value).toISOString().slice(0,16).replace('T',' '):'—';
function decimal(value) {
  if(typeof value!=='string'||value.length>1100)return null;
  const m=/^([+-]?)(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d{1,4}))?$/.exec(value);
  if(!m)return null;const power=Number(m[4]||0)-(m[3]||'').length;
  return Math.abs(power)<=2000?[BigInt((m[1]==='-'?'-':'')+m[2]+(m[3]||'')),power]:null;
}
export function macroCompare(a,b) {
  const x=decimal(a),y=decimal(b);if(!x||!y)return null;
  const p=Math.min(x[1],y[1]),left=x[0]*10n**BigInt(x[1]-p),right=y[0]*10n**BigInt(y[1]-p);
  return left===right?0:left>right?1:-1;
}
export function macroNumber(value) {
  const n=decimal(value);if(!n)return '—';const negative=n[0]<0n,absolute=negative?-n[0]:n[0],power=n[1]+2;
  const divisor=power<0?10n**BigInt(-power):1n;
  const cents=power>=0?absolute*10n**BigInt(power):absolute/divisor+(absolute%divisor*2n>=divisor?1n:0n);
  if(cents===0n&&absolute!==0n)return negative?'>-0.01':'<0.01';
  const whole=(cents/100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g,','),fraction=(cents%100n).toString().padStart(2,'0').replace(/0+$/,'');
  return `${negative&&cents?'-':''}${whole}${fraction?'.'+fraction:''}`;
}
const distinct=values=>[...new Set(values)];
const magnitude=value=>macroNumber(typeof value==='string'?value.replace(/^[-+]/,''):value);
const minutes=value=>{
  if(!Number.isSafeInteger(value)||value<0)return '—';const n=BigInt(value),c=(n*100n+30000n)/60000n;
  if(c===0n&&n!==0n)return '<0.01';return macroNumber(`${c/100n}.${(c%100n).toString().padStart(2,'0')}`);
};
const unknown=()=>({version:'research-macro-release-reading-v1',status:'unknown',changeKind:'not_compared',events:[],summary:'',details:'',references:[]});
const periodLabel=event=>event.reference_month?.match(/^\d{4}-(0[1-9]|1[0-2])$/)?`${event.reference_month} ${event.release.toUpperCase()}`:event.release.toUpperCase();

function priceDirection(reaction,view,asset,product,cutoff,eventTime,stale) {
  if(!reaction||reaction.status!=='observed')return 'unknown';
  const s=reaction.series,duration=s?.timeframe==='4h'?14400000:s?.timeframe==='1d'?86400000:0;
  if(!duration||s.asset!==asset||s.product!==product||s.provider!=='okx'||s.quote!=='USDT'||s.bar_timezone!=='UTC'
    ||!priceId.test(reaction.snapshot_id)||!hash.test(reaction.input_hash)||!hash.test(reaction.history_document)
    ||!sameTime(reaction.event_time,eventTime)||reaction.basis!=='closed_bar_bracket_not_intraday_event_return'||reaction.attribution!=='not_isolated'
    ||!known(cutoff,macroMicros(reaction.source_available_at),macroMicros(reaction.source_published_at),stamp(reaction.after_close_ms))
    ||!Number.isSafeInteger(reaction.before_close_ms)||reaction.after_close_ms-reaction.before_close_ms!==duration
    ||!(stamp(reaction.before_close_ms)<=macroMicros(eventTime)&&stamp(reaction.after_close_ms)>macroMicros(eventTime)))return 'unknown';
  const p=view?.snapshot,a=p?.analysis;
  if(!stale&&(!p||p.snapshot_id!==reaction.snapshot_id||a.input_hash!==reaction.input_hash||p.history_document!==reaction.history_document
    ||!sameTime(a.available_at,reaction.source_available_at)||!sameTime(p.published_at,reaction.source_published_at)
    ||['asset','product','timeframe','provider','quote','bar_timezone'].some(key=>a.series?.[key]!==s[key])))return 'unknown';
  const sign=macroCompare(reaction.percent_change,'0'),movement=macroCompare(reaction.after_close,reaction.before_close);
  return sign!==null&&sign===movement?sign>0?'up':sign<0?'down':'flat':'unknown';
}
function awaitingClosedWindow(reaction,view,asset,product,cutoff,eventTime,stale) {
  const event=macroMicros(eventTime),p=view?.snapshot,a=p?.analysis,duration=14400000000n;
  if(stale||event===null||reaction?.status!=='not_yet_closed'||!p||reaction.series?.asset!==asset||reaction.series?.product!==product
    ||reaction.series?.timeframe!=='4h'||p.snapshot_id!==reaction.snapshot_id||a.input_hash!==reaction.input_hash
    ||!sameTime(reaction.event_time,eventTime)||!sameTime(a.available_at,reaction.source_available_at)||!sameTime(p.published_at,reaction.source_published_at)
    ||!known(cutoff,macroMicros(reaction.source_available_at),macroMicros(reaction.source_published_at),event))return false;
  // Once the close has passed, an absent published bar is system coverage,
  // not a new market event or a reason to lock the research direction.
  return cutoff<(event/duration+1n)*duration;
}
function releaseReading(event,state,asOf,stale) {
  if(!['cpi','ppi'].includes(event.release)||!classes.has(event.classification)||!Array.isArray(event.comparisons)||event.comparisons.length!==4||!Array.isArray(event.forecasts)||!Array.isArray(event.reactions)||event.reactions.length>2)return null;
  const definitions=fields(event.release),references=[],actuals=new Map(),forecasts=new Map(),rows=[],sources=new Set();
  const head=event.actual_head;
  if(head&&head.measures?.length){
    if(head.release!==event.release||head.reference_month!==event.reference_month||!sameTime(head.event_time,event.scheduled_at))return null;
    for(const item of head.measures){
      const record=item.record,f=record?.fact,spec=definitions.find(([id])=>id===f?.metric);
      if(!spec||!factId.test(record.fact_id)||!importId.test(item.import_id)||actuals.has(f.metric)||f.asset!=='GLOBAL'||f.family!=='macro'||f.source!=='bls_curated'
        ||f.unit!=='percentage_points'||f.metadata?.reference_month!==event.reference_month||macroCompare(f.values?.actual,'0')===null
        ||[f.metadata?.series,f.metadata?.change,f.metadata?.adjustment].some((v,i)=>v!==spec[i+2])
        ||!known(asOf,macroMicros(record.recorded_at),macroMicros(f.available_at),macroMicros(f.event_time)))return null;
      actuals.set(f.metric,record);references.push(record.fact_id,item.import_id);
    }
  }
  for(const f of event.forecasts){
    if(!forecastId.test(f.forecast_id)||!definitions.some(([id])=>id===f.metric)||!providers[f.provider]||!known(asOf,macroMicros(f.known_at)))return null;
    const key=f.forecast_id+':'+f.metric;if(forecasts.has(key))return null;forecasts.set(key,f);
  }
  for(const [metric,label] of definitions){
    const candidates=event.comparisons.filter(p=>p.metric===metric);if(candidates.length!==1)return null;
    const p=candidates[0],record=actuals.get(metric),selected=p.forecast_id?forecasts.get(p.forecast_id+':'+metric):null;
    if(!pairStates.has(p.status)||(record?.fact_id||null)!==p.actual_fact_id||p.forecast_id&&!selected)return null;
    if(selected){references.push(selected.forecast_id);if(selected.source_attempt_id){if(!attemptId.test(selected.source_attempt_id))return null;references.push(selected.source_attempt_id);}}
    if(p.status==='paired'){
      const sign=macroCompare(record?.fact?.values?.actual,selected?.value),difference=macroCompare(p.difference_pp,'0');
      if(!record||!selected||!['system_observed','source_reported'].includes(p.pre_release_basis)||!sameTime(selected.scheduled_at,event.scheduled_at)
        ||selected.reference_month!==null&&selected.reference_month!==event.reference_month||sign===null||difference!==sign||p.classification!==(sign>0?'above':sign<0?'below':'in_line'))return null;
    }else if(p.difference_pp!==null||p.classification!=='unavailable')return null;
    const phrase=p.status==='paired'?`${label}${p.classification==='in_line'?'符合所存预期':`${p.classification==='above'?'高于':'低于'}所存预期${magnitude(p.difference_pp)}个百分点`}`:null;
    const source=selected?`${providers[selected.provider]}，快照${selected.source_snapshot_at?utc(selected.source_snapshot_at)+' UTC':selected.source_published_on||selected.source_published_at&&utc(selected.source_published_at)+' UTC'||'—'}，系统收录${utc(selected.known_at)} UTC`:'';
    if(source)sources.add(source);
    const detail=`${label}：公布${record?macroNumber(record.fact.values.actual)+'%':'—'} / 预期${selected?.value!==null&&selected?macroNumber(selected.value)+'%':'—'} / ${p.status==='paired'?`差${macroCompare(p.difference_pp,'0')>0?'+':''}${macroNumber(p.difference_pp)}个百分点`:pairLabels[p.status]}`;
    rows.push({metric,label,status:p.status,classification:p.classification,phrase,detail});
  }
  const prices={fourHour:'unknown',daily:'unknown'},priceSummaries=[],priceDetails=[];let fourHourWindow='unavailable';
  for(const [tf,key,label] of [['4h','fourHour','4H'],['1d','daily','日线']]){
    const reaction=event.reactions?.find(r=>r.series?.timeframe===tf),view=state.data?.prices?.find(v=>v.series?.asset===state.asset&&v.series?.product===state.product&&v.series?.timeframe===tf);
    prices[key]=priceDirection(reaction,view,state.asset,state.product,asOf,event.scheduled_at,stale);
    if(tf==='4h')fourHourWindow=prices[key]!=='unknown'?'observed':awaitingClosedWindow(reaction,view,state.asset,state.product,asOf,event.scheduled_at,stale)?'not_yet_closed':'unavailable';
    if(prices[key]==='unknown')continue;
    references.push(reaction.snapshot_id);
    priceSummaries.push(`${state.asset}公告前后${label}收盘${prices[key]==='flat'?'持平':`${prices[key]==='up'?'上涨':'下跌'}${magnitude(reaction.percent_change)}%`}`);
    priceDetails.push(`${label}：${new Date(reaction.before_close_ms).toISOString().slice(0,16).replace('T',' ')}至${new Date(reaction.after_close_ms).toISOString().slice(0,16).replace('T',' ')} UTC，${macroNumber(reaction.before_close)}至${macroNumber(reaction.after_close)} USDT；端点距公告前${minutes(reaction.before_event_gap_ms)}分钟、后${minutes(reaction.after_event_gap_ms)}分钟`);
  }
  const paired=rows.filter(r=>r.status==='paired'),main=[rows[2],rows[0]].filter(r=>r.phrase);
  const facts=main.length?main:paired.slice(0,2);
  const label=periodLabel(event),when=event.scheduled_at?`（${utc(event.scheduled_at)} UTC）`:'';
  const summary=actuals.size?`${label}${when}：${facts.map(r=>r.phrase).join('；')||'公布已记录，预期对照—'}；${priceSummaries[0]||'价格反应—'}。`:'';
  return {release:event.release,referenceMonth:event.reference_month,scheduledAt:event.scheduled_at,classification:event.classification,
    availability:stale||head?.status==='stale'?'last_known':actuals.size||event.forecasts.length?'observed':'unknown',actualMetrics:definitions.map(r=>r[0]).filter(id=>actuals.has(id)),pairedMetrics:paired.map(r=>r.metric),fourHour:prices.fourHour,daily:prices.daily,fourHourWindow,
    summary,details:`${label}${when}：${rows.map(r=>r.detail).join('；')}${sources.size?'。预期来源：'+[...sources].join('；'):''}${priceDetails.length?'。'+priceDetails.join('；'):''}。`,references:distinct(references)};
}

export function classifyMacroReleases(state) {
  const value=state.macroReleases,result=unknown(),cutoff=macroMicros(state.data?.generated_at),asOf=macroMicros(value?.current?.as_of);
  if(state.macroReleasesError!==undefined&&typeof state.macroReleasesError!=='boolean'||cutoff===null||asOf===null||asOf>cutoff||!state.macroReleasesError&&asOf!==cutoff||value?.schema_version!=='research-macro-analysis-v1'
    ||value.asset!==state.asset||value.product!==state.product||value.source_scope!=='global_releases_plus_bound_market_prices'||!kinds.has(value.change_kind)
    ||!Array.isArray(value.current.events)||value.current.events.length>4)return result;
  const stale=Boolean(state.macroReleasesError)||asOf!==cutoff;
  for(const event of value.current.events){const row=releaseReading(event,state,asOf,stale);if(row)result.events.push(row);}
  const observed=result.events.filter(e=>e.availability!=='unknown');
  result.status=!observed.length?'unknown':stale||observed.some(e=>e.availability==='last_known')?'last_known':'observed';
  result.changeKind=value.change_kind;
  result.summary=(stale?'上次宏观观察：':'')+result.events.map(e=>e.summary).filter(Boolean).join(' ');
  result.details=result.events.filter(e=>e.availability!=='unknown').map(e=>e.details).join(' ');
  result.references=distinct(result.events.flatMap(e=>e.references));
  if(!result.summary||result.status==='unknown')result.summary='';
  return result;
}

// Remove only a matched, already observed CPI/PPI event from the legacy pending
// schedule interpretation. The original calendar remains frozen in inputs.
export function calendarAfterKnownReleases(state,context) {
  if(context.status!=='observed'||!state.calendar?.events)return state;
  const completed=context.events.filter(e=>e.availability==='observed'&&e.actualMetrics.length&&e.classification!=='stale');
  return {...state,calendar:{...state.calendar,events:state.calendar.events.filter(event=>!completed.some(e=>event.event_key==='us_'+e.release&&sameTime(event.scheduled_at,e.scheduledAt)))}};
}

export function macroContextText(state,context=classifyMacroReleases(state)) {
  const cutoff=macroMicros(state.data?.generated_at),summaries=[context.summary],details=[context.details],references=[...context.references];let policySummary='';
  if(cutoff===null)return {summary:'—',releaseSummary:'',policySummary:'',details:'',references:[]};
  const v=state.macroContext,source=v?.sources?.find(s=>s.source==='fed_policy'),record=source?.facts?.[0],f=record?.fact;
  if(v?.schema_version==='research-macro-context-v1'&&v.scope==='GLOBAL'&&attemptId.test(source?.publication_attempt_id)
    &&known(cutoff,macroMicros(v.as_of),macroMicros(source.published_at),macroMicros(record?.recorded_at),macroMicros(f?.event_time),macroMicros(f?.available_at))
    &&factId.test(record?.fact_id)&&f.asset==='GLOBAL'&&f.family==='macro'&&f.source==='federal_reserve'&&f.metric==='fed_target_range'
    &&f.unit==='percentage_points'&&f.formula_version==='fed-policy-document-v1'&&[0,1].includes(macroCompare(f.values?.lower,'0'))&&[-1,0].includes(macroCompare(f.values?.upper,'100'))&&macroCompare(f.values?.lower,f.values?.upper)===-1){
    const current=!state.macroContextError&&sameTime(v.as_of,state.data.generated_at)&&source.status==='ready';
    const text=`${current?'':'上次政策文档：'}${utc(f.event_time)} UTC联邦基金目标区间为${macroNumber(f.values.lower)}%至${macroNumber(f.values.upper)}%。`;
    details.push(text);references.push(record.fact_id,source.publication_attempt_id);
    if(current&&cutoff-macroMicros(f.event_time)<=172800000000n){summaries.push(text);policySummary=text;}
  }
  const calendar=state.calendar;
  if(calendar?.schema_version==='research-macro-calendar-v1'&&calendar.scope==='GLOBAL'&&calendar.status==='schedule_only'
    &&/^research-calendar:[0-9a-f]{64}$/.test(calendar.calendar_id)&&known(cutoff,macroMicros(calendar.as_of))&&Array.isArray(calendar.events)){
    const labels={us_cpi:'美国CPI',us_ppi:'美国PPI',us_nfp:'美国非农',fomc:'FOMC'};
    const events=calendar.events.filter(e=>labels[e.event_key]&&known(cutoff,macroMicros(e.available_at))&&(
      e.time_precision==='minute'?macroMicros(e.scheduled_at)!==null&&macroMicros(e.scheduled_at)>=cutoff
        :e.time_precision==='date'&&macroMicros(e.local_day_start)!==null&&macroMicros(e.local_day_end)!==null&&macroMicros(e.local_day_end)>cutoff));
    events.sort((a,b)=>{const x=macroMicros(a.scheduled_at||a.local_day_start),y=macroMicros(b.scheduled_at||b.local_day_start);return x<y?-1:x>y?1:0;});
    const e=events[0];
    if(e){
      const current=!state.calendarError&&sameTime(calendar.as_of,state.data.generated_at);
      const label=e.time_precision==='date'&&macroMicros(e.local_day_start)<=cutoff?'今日已列事件':'下一已列事件';
      const text=`${current?label:'上次排期'}：${labels[e.event_key]}，${e.time_precision==='minute'?utc(e.scheduled_at)+' UTC':e.local_date+'（纽约日期）'}。`;
      details.push(text);references.push(calendar.calendar_id);summaries.push(text);
    }
  }
  return {summary:summaries.filter(Boolean).join(' ')||'—',releaseSummary:context.summary,policySummary,details:details.filter(Boolean).join(' '),references:distinct(references)};
}
