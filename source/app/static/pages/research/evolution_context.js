// Archive-prefix weekly location and changes to a previously published pair.
// This observation adds no direction vote, permission, score or probability.
import { macroMicros, macroNumber, macroCompare } from "./macro_release_context.js";
const period=tf=>tf==='4h'?'4H':'日线';
const utc=ms=>new Date(ms).toISOString().slice(0,16).replace('T',' ')+' UTC';
const empty=()=>({status:'unknown',eventId:null,weeklyStatus:'not_compared',weeklyContacts:[],weeklySummary:'',changeKind:'not_compared',changeSummary:'',notice:''});
const blank=()=>({version:'research-divergence-evolution-reading-v1',fourHour:empty(),daily:empty(),summary:'',focus:'',notice:'',references:[]});
const canonical=value=>Array.isArray(value)?'['+value.map(canonical).join(',')+']':value&&typeof value==='object'?'{'+Object.keys(value).sort().map(k=>JSON.stringify(k)+':'+canonical(value[k])).join(',')+'}':JSON.stringify(value);
// Lossless transport only. Repeated evidence/anchors share a backward JSON
// reference; every original field is restored before any frozen reader runs.
const poolFields=['observations','classicModels','macroReleases','divergences','divergenceEvolution'];
const poolVersion='research-capture-json-pool-v2',refKey='$reading_ref';
export function expandCaptureInputs(state){
  if(!Object.hasOwn(state,'capturePool'))return state;
  const p=state.capturePool,fail=()=>{throw new Error('Invalid capture pool');};
  const dictionary=p?.schema_version===poolVersion,keys=p?.keys;
  if(!p||Object.keys(p).sort().join(',')!==(dictionary?'fields,keys,nodes,schema_version':'fields,nodes,schema_version')
    ||![poolVersion,'research-capture-json-pool-v1'].includes(p.schema_version)
    ||dictionary&&(!Array.isArray(keys)||keys.length<1||keys.length>1500||new Set(keys).size!==keys.length
      ||keys.some(k=>typeof k!=='string'||!k.length||Array.from(k).length>120||[refKey,'__proto__','constructor','prototype'].includes(k)))
    ||!p.fields||Array.isArray(p.fields)||typeof p.fields!=='object'||!Object.keys(p.fields).length
    ||Object.keys(p.fields).some(k=>!poolFields.includes(k)||state[k]!==null)
    ||!Array.isArray(p.nodes)||p.nodes.length<1||p.nodes.length>1500)fail();
  const decoded=[],used=new Set();let wireNodes=20000;
  function read(v,limit){
    if(--wireNodes<0)fail();
    if(Array.isArray(v))return v.map(x=>read(x,limit));
    if(v&&typeof v==='object'){
      if(Object.hasOwn(v,refKey)){
        const i=v[refKey];if(Object.keys(v).length!==1||!Number.isSafeInteger(i)||i<0||i>=limit)fail();
        used.add(i);return decoded[i];
      }
      return Object.fromEntries(Object.entries(v).map(([k,x])=>{
        if(dictionary){if(!/^(0|[1-9]\d*)$/.test(k)||!Number.isSafeInteger(Number(k))||Number(k)>=keys.length)fail();k=keys[Number(k)];}
        if(['__proto__','constructor','prototype'].includes(k))fail();return [k,read(x,limit)];
      }));
    }
    if(v!==null&&!['string','boolean'].includes(typeof v)&&!Number.isSafeInteger(v))fail();
    return v;
  }
  for(const node of p.nodes){
    if(typeof node==='string'){
      if(!dictionary||Array.from(node).length<48||Array.from(node).length>64000)fail();
    }else if(!node||typeof node!=='object'||Object.hasOwn(node,refKey))fail();
    decoded.push(read(node,decoded.length));
  }
  const {capturePool,...rest}=state,result={...rest,...Object.fromEntries(Object.entries(p.fields).map(([k,v])=>[k,read(v,decoded.length)]))};
  if(used.size!==decoded.length)fail();
  let remaining=40000,chars=1000000;
  function budget(v,depth=0){
    if(--remaining<0||depth>30)fail();
    if(typeof v==='string')chars-=new TextEncoder().encode(v).length;
    else if(Array.isArray(v))v.forEach(x=>budget(x,depth+1));
    else if(v&&typeof v==='object')for(const [k,x] of Object.entries(v)){chars-=new TextEncoder().encode(k).length;budget(x,depth+1);}
    if(chars<0)fail();
  }
  budget(result);return result;
}
export function compactCaptureInputs(state,{minimumBytes=350000,internStrings=true}={}){
  state=expandCaptureInputs(state);
  if(new TextEncoder().encode(JSON.stringify(state)).length<minimumBytes)return state;
  const fields=Object.fromEntries(poolFields.filter(k=>state[k]!=null).map(k=>[k,state[k]]));
  const counts=new Map(),seen=new Map(),nodes=[],keys=[],keyIds=new Map();
  function keyId(k){
    if(!keyIds.has(k)){keyIds.set(k,keys.length);keys.push(k);}
    return String(keyIds.get(k));
  }
  function key(v){return internStrings&&typeof v==='string'&&Array.from(v).length>=48?JSON.stringify(v):v&&typeof v==='object'?canonical(v):null;}
  function count(v){
    if(internStrings&&typeof v==='string'&&Array.from(v).length>=48){const k=key(v);counts.set(k,(counts.get(k)||0)+1);return;}
    if(!v||typeof v!=='object')return;
    if(Object.hasOwn(v,refKey))throw new Error('Reserved capture key');
    const k=key(v);if(k.length>=128)counts.set(k,(counts.get(k)||0)+1);
    Object.values(v).forEach(count);
  }
  count(fields);
  function encode(v){
    const k=key(v),share=k!==null&&(counts.get(k)||0)>1;
    if(share&&seen.has(k))return {[refKey]:seen.get(k)};
    const encoded=Array.isArray(v)?v.map(encode):v&&typeof v==='object'
      ?Object.fromEntries(Object.entries(v).map(([name,x])=>[keyId(name),encode(x)])):v;
    if(!share)return encoded;
    const i=nodes.length;nodes.push(encoded);seen.set(k,i);return {[refKey]:i};
  }
  const encoded=Object.fromEntries(Object.entries(fields).map(([name,v])=>[name,encode(v)]));
  if(nodes.length>1500&&internStrings)return compactCaptureInputs(state,{minimumBytes:0,internStrings:false});
  if(nodes.length>1500||keys.length>1500)return state;
  if(!nodes.length)return state;
  const packed={...state,...Object.fromEntries(Object.keys(fields).map(k=>[k,null])),
    capturePool:{schema_version:poolVersion,fields:encoded,nodes,keys}};
  // Small states retain their ordinary representation. Pooling never removes
  // an event, source, failure flag or field to pass the capture size limit.
  return JSON.stringify(packed).length<JSON.stringify(state).length?packed:state;
}
export function matchesEvolutionCurrent(value,current){
  try{return Boolean(value?.current&&current&&canonical(value.current)===canonical({...current,as_of:value.current.as_of}));}catch{return false;}
}
function weeklyText(weekly,eventId,tf){
  if(!eventId)return {weeklyStatus:'not_compared',weeklyContacts:[],weeklySummary:''};
  const o=weekly?.observations?.find(o=>o.event_id===eventId);
  const status=o?.status||weekly?.status||'not_compared';
  const unavailable={not_requested:'未绑定日线来源',not_known:'日线来源当时不可知',unreadable:'日线档案不可读',source_after_price:'日线截止晚于本周期',insufficient_history:'完整周历史不足',history_gapped:'周线前缀存在缺口',source_lag:'最近完整周缺失',unsupported_precision:'价格精度不支持',not_compared:'没有可比较的触位投影'};
  if(status!=='projected'||!o)return {weeklyStatus:status,weeklyContacts:[],weeklySummary:`${period(tf)}形成位置：周线${unavailable[status]||'投影缺失'}。`};
  const contacts=o.contacts.map(c=>`周线${c.label.replace('Fib retracement ','Fib回撤').replace('Fib extension ','Fib拓展')} ${macroNumber(c.lower)}${macroCompare(c.lower,c.upper)===0?'':'至'+macroNumber(c.upper)}（触碰根收盘在${{below:'下方',inside:'其内',above:'上方'}[c.close_position]}）`);
  const missing=o.missing_ema_periods.length?`；EMA${o.missing_ema_periods.join('/')}完整周不足`:'';
  return {weeklyStatus:status,weeklyContacts:contacts,weeklySummary:`${period(tf)}形成位置：${contacts.length?contacts.join('、'):'未与可计算周线参考相交'}。按日线档案保留前缀回算，非当时已观察记录；仅用触碰前已闭合${o.closed_weeks}周，截至${utc(o.basis_close_ms)}${missing}；Fib ${o.fibonacci_status==='ready'?'当时已确认':o.fibonacci_status==='insufficient_structure'?'当时结构不足':'当时不可用'}。`};
}
function changeText(change,tf){
  if(!change)return {changeKind:'not_compared',changeSummary:'',notice:''};
  if(change.kind!=='compared'){
    const text=`${period(tf)}背离对照：${change.summary}`;
    return {changeKind:change.kind,changeSummary:text,notice:['input_revised','method_changed','basis_changed'].includes(change.kind)?text:''};
  }
  const rank=c=>c.market_event?0:c.kind==='expired'?1:2;
  const items=change.changes.filter(c=>!['continued','observation_updated'].includes(c.kind)).sort((a,b)=>rank(a)-rank(b)||b.second_open_ms-a.second_open_ms||a.event_id.localeCompare(b.event_id)).slice(0,4);
  const rows=items.map(c=>`${c.role==='support'?'低点':'高点'}配对（${utc(c.second_open_ms)}）：${c.summary}${c.price_basis==='previous_frozen_pair'?`；沿用前序验证位${macroNumber(c.validation)}、失效位${macroNumber(c.invalidation)}`:''}${!c.current_projection_contains_pair?'；当前有限检测窗口已不含该配对':''}${c.geometry_revised?'；当前重估几何另有修订':''}${['revised','basis_changed','coverage_changed'].includes(c.weekly_change)?'；周线参考输入或覆盖变化':''}`);
  const basis=change.basis_changed?'窗口起点变化，动量重算不作同口径强弱对比；价格仍沿用前序冻结配对。':'';
  const text=`${period(tf)}背离对照：${basis}${rows.length?rows.join('。')+'。':'没有新的价格生命周期变化。'}`;
  let important=items.findIndex(c=>c.market_event);
  if(important<0)important=items.findIndex(c=>c.kind==='expired');
  if(important<0)important=0;
  const notice=rows.length||basis?`${period(tf)}背离对照：${rows.length?rows[important]+'。':''}${basis?'动量计算起点变化；价格仍按前序冻结边界核验。':''}`:'';
  return {changeKind:change.kind,changeSummary:text,notice};
}
function focusText(row,tf){
  if(!row.weeklySummary||row.weeklyStatus!=='projected')return row.weeklySummary;
  const contacts=row.weeklyContacts.slice(0,3).map(c=>c.split('（')[0]);
  return `${row.status==='last_known'?'上次证据 · ':''}${period(tf)}周线触位（档案回算）：${contacts.length?contacts.join('、')+(row.weeklyContacts.length>3?'等':''):'未与可计算周线参考相交'}。`;
}
export function classifyDivergenceEvolution(state,divergence){
  const result=blank();
  try{
    const raw=state.divergenceEvolution;
    const value=raw?.schema_version==='research-divergence-evolution-attachment-v1'
      ? {...raw,schema_version:'research-divergence-evolution-v1',current:{...state.divergences?.current,as_of:raw.as_of}}:raw;
    const cutoff=macroMicros(state.data?.generated_at),at=macroMicros(value?.as_of);
    if(!value||value.schema_version!=='research-divergence-evolution-v1'||value.asset!==state.asset||value.product!==state.product
      ||cutoff===null||at===null||at>cutoff||!matchesEvolutionCurrent(value,state.divergences?.current))return result;
    for(const [tf,key,weekly,change] of [['4h','fourHour',value.weekly_four_hour,value.four_hour],['1d','daily',value.weekly_daily,value.daily]]){
      const base=divergence?.[key];if(!base||base.status==='unknown')continue;
      const frame=value.current[tf==='4h'?'four_hour':'daily'];
      if(!frame||change&&change.current_snapshot_id!==frame.snapshot_id||weekly&&weekly.snapshot_id!==frame.snapshot_id)return blank();
      const old=base.status==='last_known'||state.divergenceEvolutionError||at!==cutoff;
      const row={status:old?'last_known':'observed',eventId:base.eventId,...weeklyText(weekly,base.eventId,tf),...changeText(change,tf)};
      if(old){if(row.weeklySummary)row.weeklySummary='上次证据 · '+row.weeklySummary;if(row.changeSummary)row.changeSummary='上次证据 · '+row.changeSummary;if(row.notice)row.notice='上次证据 · '+row.notice;}
      result[key]=row;
    }
    result.references=[...new Set(value.dependency_snapshot_ids)];
    result.summary=[result.fourHour,result.daily].flatMap(r=>[r.weeklySummary,r.changeSummary]).filter(Boolean).join(' ');
    result.focus=focusText(result[state.timeframe==='1d'?'daily':'fourHour'],state.timeframe);
    result.notice=[result.fourHour.notice,result.daily.notice].filter(Boolean).join(' ');
    return result;
  }catch{return blank();}
}
