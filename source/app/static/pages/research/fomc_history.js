// Known policy facts and independent closed-price observations. No direction vote.
import {macroMicros,macroNumber,macroCompare} from "./macro_release_context.js";
const id=/^fomc-release:[0-9a-f]{64}$/,hash=/^[0-9a-f]{64}$/,priceId=/^research-price:[0-9a-f]{64}$/;
const sameTime=(a,b)=>macroMicros(a)!==null&&macroMicros(a)===macroMicros(b);
const known=(cutoff,...values)=>values.every(v=>v!==null&&v<=cutoff);
const stamp=n=>Number.isSafeInteger(n)?BigInt(n)*1000n:null;
const utc=s=>macroMicros(s)!==null?new Date(s).toISOString().slice(0,16).replace('T',' '):'—';
const empty=()=>({version:'research-fomc-reading-v1',status:'unavailable',asOf:null,events:[],changeKind:'not_compared',nativeComparison:'not_compared',summary:'',details:'',references:[]});
function decisionKnown(d,cutoff){
 return d&&id.test(d.fact_id)&&hash.test(d.document_sha256)&&hash.test(d.previous_document_sha256)
 &&/^\d{4}-\d\d-\d\d$/.test(d.local_date)&&new RegExp('^https://www\\.federalreserve\\.gov/newsevents/pressreleases/monetary'+d.local_date.replaceAll('-','')+'[a-z]\\.htm$').test(d.source_url)
 &&known(cutoff,macroMicros(d.published_at),macroMicros(d.available_at),macroMicros(d.recorded_at))
 &&macroMicros(d.published_at)<=macroMicros(d.available_at)&&macroMicros(d.available_at)<=macroMicros(d.recorded_at)
 &&d.unit==='percentage_points'&&macroCompare(d.lower,d.upper)===-1
 &&({maintain:0,raise:1,lower:-1})[d.action]===macroCompare(d.change_basis_points,'0');
}
function window(r,state,cutoff,when,stale){
 const s=r?.series,tf=s?.timeframe,duration=tf==='4h'?14400000:tf==='1d'?86400000:0;
 const unavailable={timeframe:tf||'4h',status:'unavailable',text:'—',percentChange:null,beforeAt:null,afterAt:null};
 if(!duration||s.asset!==state.asset||s.product!==state.product||s.provider!=='okx'||s.quote!=='USDT'||s.bar_timezone!=='UTC'||!sameTime(r.event_time,when))return unavailable;
 if(r.status!=='observed'){
  const first=(macroMicros(when)/14400000000n+1n)*14400000000n;
  const awaiting=tf==='4h'&&r.status==='not_yet_closed'&&cutoff<first;
  return {...unavailable,status:awaiting?'awaiting_close':r.status==='not_yet_closed'?'coverage_gap':r.status,text:awaiting?'等待首个收盘':'—'};
 }
 const p=state.data?.prices?.find(v=>v.series?.asset===state.asset&&v.series?.product===state.product&&v.series?.timeframe===tf)?.snapshot;
 if(!priceId.test(r.snapshot_id)||!hash.test(r.input_hash)||!hash.test(r.history_document)||!hash.test(r.sample_input_hash)
 ||r.basis!=='closed_bar_bracket_not_intraday_event_return'||r.attribution!=='not_isolated'
 ||!known(cutoff,macroMicros(r.source_available_at),macroMicros(r.source_published_at),stamp(r.after_close_ms))
 ||!Number.isSafeInteger(r.before_close_ms)||r.after_close_ms-r.before_close_ms!==duration
 ||stamp(r.before_close_ms)>macroMicros(when)||stamp(r.after_close_ms)<=macroMicros(when)
 ||!stale&&(!p||p.snapshot_id!==r.snapshot_id||p.analysis.input_hash!==r.input_hash||p.history_document!==r.history_document
 ||!sameTime(p.analysis.available_at,r.source_available_at)||!sameTime(p.published_at,r.source_published_at)))return unavailable;
 const sign=macroCompare(r.percent_change,'0');if(sign===null||sign!==macroCompare(r.after_close,r.before_close))return unavailable;
 return {timeframe:tf,status:'observed',text:sign===0?'持平':`${sign>0?'上涨':'下跌'}${macroNumber(r.percent_change.replace(/^[-+]/,''))}%`,percentChange:r.percent_change,beforeAt:r.before_close_ms,afterAt:r.after_close_ms};
}
function nativePolicy(state,latest,cutoff){
 const raw=state.macroContext;
 if(!latest||state.macroContextError||!sameTime(raw?.as_of,state.data?.generated_at))return 'not_compared';
 const source=raw.sources?.find(s=>s.source==='fed_policy'),record=source?.facts?.[0],f=record?.fact;
 if(!f||f.metric!=='fed_target_range'||f.source!=='federal_reserve'||f.unit!=='percentage_points'||f.formula_version!=='fed-policy-document-v1'
 ||!known(cutoff,macroMicros(f.event_time),macroMicros(f.available_at),macroMicros(record.recorded_at)))return 'not_compared';
 if(!sameTime(f.event_time,latest.publishedAt)||f.source_url!==latest.sourceUrl)return 'different_event';
 const lower=macroCompare(f.values?.lower,latest.lower),upper=macroCompare(f.values?.upper,latest.upper);
 if(lower===null||upper===null)return 'not_compared';
 return lower===0&&upper===0&&f.metadata?.action===latest.action?'match':'conflict';
}
function change(raw){
 const p=raw.previous,c=raw.current;if(!p)return 'not_compared';
 const before=new Map(p.events.map(e=>[e.decision.fact_id,e]));
 const added=c.events.filter(e=>!before.has(e.decision.fact_id));
 if(added.length){
  const prior=macroMicros(p.as_of),newlyKnown=added.filter(e=>macroMicros(e.decision.recorded_at)>prior);
  if(newlyKnown.some(e=>macroMicros(e.decision.published_at)>prior))return 'new_policy_observed';
  if(newlyKnown.some(e=>p.events.some(o=>sameTime(o.decision.published_at,e.decision.published_at))))return 'policy_evidence_revised';
  return newlyKnown.length===added.length?'history_observation_added':'coverage_changed';
 }
 if(c.events.length!==p.events.length)return 'coverage_changed';
 for(const e of c.events){const old=before.get(e.decision.fact_id);if(!old)return 'coverage_changed';
  for(let i=0;i<2;i++){
   if(e.reactions[i].status!==old.reactions[i].status)return 'coverage_changed';
   if(e.reactions[i].sample_input_hash!==old.reactions[i].sample_input_hash)return 'price_input_revised';
  }
 }
 return sameTime(c.as_of,p.as_of)?'same_cutoff':'same_evidence';
}
export function classifyFomcHistory(state){
 const raw=state.fomcContext,cutoff=macroMicros(state.data?.generated_at),c=raw?.current;
 if(!raw||raw.decision_verification_version!=='registered-fomc-document-v1'||raw.schema_version!=='research-fomc-market-context-v1'||raw.asset!==state.asset||raw.product!==state.product||cutoff===null
 ||macroMicros(c?.as_of)===null||macroMicros(c.as_of)>cutoff||!Array.isArray(c.events)||c.events.length>8
 ||!state.fomcContextError&&!sameTime(c.as_of,state.data?.generated_at))return empty();
 if(!Array.isArray(c.issues)||!Array.isArray(c.source_errors))return empty();
 if(raw.previous){const p=raw.previous,t=macroMicros(p.as_of);
  if(t===null||t>macroMicros(c.as_of)||!Array.isArray(p.events)||p.events.length>8
   ||p.events.some(e=>!decisionKnown(e.decision,t)||!Array.isArray(e.reactions)||e.reactions.length!==2
    ||e.reactions.some((r,i)=>r.series?.timeframe!==['4h','1d'][i]||r.series?.asset!==state.asset||r.series?.product!==state.product)))return empty();
 }
 const at=macroMicros(c.as_of),stale=Boolean(state.fomcContextError)||at<cutoff,events=[];
 for(const e of c.events){const d=e.decision;
  if(!decisionKnown(d,at)||!Array.isArray(e.reactions)||e.reactions.length!==2||e.reactions[0].series?.timeframe!=='4h'||e.reactions[1].series?.timeframe!=='1d')return empty();
  const amount=macroNumber(d.change_basis_points.replace(/^[-+]/,''));
  const movement=d.action==='maintain'?'较上次维持不变':`较上次${d.action==='raise'?'上调':'下调'}${amount}基点`;
  events.push({id:d.fact_id,localDate:d.local_date,publishedAt:d.published_at,knownAt:d.recorded_at,action:d.action,lower:d.lower,upper:d.upper,basisPoints:d.change_basis_points,
   label:`${movement}，目标${macroNumber(d.lower)}%–${macroNumber(d.upper)}%`,sourceUrl:d.source_url,
   windows:e.reactions.map(r=>window(r,state,at,d.published_at,stale))});
 }
 if(new Set(events.map(e=>e.id)).size!==events.length)return empty();
 const native=nativePolicy(state,events[0],at),references=[...new Set([...(c.events||[]),...(raw.previous?.events||[])].flatMap(e=>[e.decision.fact_id,...e.reactions.map(r=>r.snapshot_id).filter(Boolean)]))];
 const summary=events.length?`${events[0].localDate} FOMC：${events[0].label}`:'';
 const details=events.map(e=>`${utc(e.publishedAt)} UTC：${e.label}；4H收盘窗口${e.windows[0].text}，日线收盘窗口${e.windows[1].text}。`).join(' ')
  +(native==='conflict'?' 同次声明的政策记录存在差异。':'');
 return {version:'research-fomc-reading-v1',status:stale?'last_known':events.length?c.issues?.length||c.source_errors?.length?'partial':'observed':c.issues?.length?'partial':'missing',asOf:c.as_of,events,changeKind:change(raw),nativeComparison:native,summary,details,references};
}
export function applyFomcHistory(state,reading){
 const policy=classifyFomcHistory(state);reading.fomcPolicy=policy;
 if(policy.events.length)reading.reasons.push({id:'fomc_history',label:'政策决定与公告价格窗口',text:policy.details,refs:policy.references,time:policy.asOf});
 reading.inputIds=[...new Set([...reading.inputIds,...policy.references])];
 return reading;
}
