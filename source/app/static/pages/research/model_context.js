// Versioned model provenance; no independent direction vote or execution permission.
const kinds=new Set(['not_compared','scope_changed','method_changed','input_revised','same_close','late_knowledge','nonadjacent','coverage_changed','model_ended','same_model_advanced','same_model_refit','rolling_reselection','model_reselected']);
const events=new Set(['none','inside_held','crossed_above','crossed_below','returned_inside','held_above','held_below','touched_upper','touched_lower']);
const positions=new Set(['above','at_upper','inside','at_lower','below']);
const time=(s)=>typeof s==='string'?Date.parse(s):NaN;
const unknown=()=>({status:'unknown',kind:'not_compared',priceEvent:'none',summary:'—',references:[]});

function boundFrame(frame,view,cutoff,asset,product,period) {
  const p=view?.snapshot,a=p?.analysis,c=frame?.classic;
  return view?.status==='ready'&&p&&a&&c&&c.snapshot_id===p.snapshot_id&&c.input_hash===a.input_hash
    &&c.event_time_ms===a.event_time_ms&&time(c.source_available_at)===time(a.available_at)&&time(c.source_published_at)===time(p.published_at)
    &&['asset','product','timeframe','provider','quote','bar_timezone'].every((key)=>c.series?.[key]===a.series?.[key])
    &&c.series.asset===asset&&c.series.product===product&&c.series.timeframe===period
    &&[c.event_time_ms,time(c.source_available_at),time(c.source_published_at)].every((stamp)=>Number.isSafeInteger(stamp)&&stamp<=cutoff);
}

export function classifyClassicModelContext(state) {
  const result={version:'research-classic-model-context-v1',fourHour:unknown(),daily:unknown(),summary:'',notice:''};
  const cutoff=time(state.data?.generated_at);
  const history=!state.observationsError&&time(state.observations?.as_of)===cutoff?state.observations?.historical_research:null;
  const views=state.data?.prices||[];
  if(!Number.isSafeInteger(cutoff)||state.priceReadError)return result;
  for(const [period,key] of [['4h','fourHour'],['1d','daily']]){
    const read=state.classicModels?.[key],current=views.find((v)=>v.series?.asset===state.asset&&v.series?.product===state.product&&v.series?.timeframe===period);
    if(state.classicModelsErrors?.[key]||read?.schema_version!=='research-classic-model-comparison-v1'
      ||time(read.as_of)!==cutoff||!boundFrame(read.current,current,cutoff,state.asset,state.product,period))continue;
    const change=read.change;
    if(!change||!kinds.has(change.kind)||!events.has(change.price_event)||typeof change.summary!=='string'||change.summary.length>1000)continue;
    const previous=history?.status==='ready'?history.prices?.find((v)=>v.series?.asset===state.asset&&v.series?.product===state.product&&v.series?.timeframe===period):null;
    if(previous){
      if(time(read.previous_as_of)!==time(history.as_of)||!boundFrame(read.previous,previous,time(history.as_of),state.asset,state.product,period))continue;
    }else if(read.previous!==null||read.previous_as_of!==null||change.kind!=='not_compared')continue;
    if(change.price_event!=='none'){
      const before=read.previous?.classic,after=read.current.classic,duration=period==='4h'?14400000:86400000;
      if(!['same_model_advanced','same_model_refit'].includes(change.kind)||change.price_basis!=='previous_frozen_model'
        ||!positions.has(change.previous_position)||!positions.has(change.current_position)
        ||!before?.primary?.current||!after.primary?.current||after.event_time_ms-before.event_time_ms!==duration
        ||Math.max(time(before.source_available_at),time(before.source_published_at))>=after.event_time_ms
        ||read.previous.status!=='ready'||read.current.status!=='ready'
        ||read.previous.basis?.model_id!==read.current.basis?.model_id)continue;
    }
    const silent=['not_compared','same_close','scope_changed','method_changed','late_knowledge','nonadjacent','coverage_changed'].includes(change.kind);
    result[key]={status:'observed',kind:change.kind,priceEvent:change.price_event,summary:silent?'—':change.summary,
      references:[read.current.classic.snapshot_id,read.previous?.classic.snapshot_id].filter(Boolean)};
    const significant=['crossed_above','crossed_below','returned_inside'].includes(change.price_event)
      ||['input_revised','model_ended','rolling_reselection','model_reselected'].includes(change.kind)
      ||change.kind==='same_model_refit'&&change.current_position!==null&&change.current_position!==read.current.classic.primary?.position;
    if(!result.notice&&significant)result.notice=`${period==='4h'?'4H':'日线'}：${change.summary}`;
  }
  result.summary=[['4H',result.fourHour],['日线',result.daily]].filter(([,p])=>p.summary!=='—').map(([label,p])=>`${label}：${p.summary}`).join(' ');
  return result;
}
