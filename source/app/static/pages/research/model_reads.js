// Shared detail request cancellation/generation guard; no new timers or jobs.
export async function readClassicModels({api,asset,product,cutoff,prices,observations,signal,current}) {
  const values={fourHour:null,daily:null},errors={fourHour:false,daily:false};
  if(!cutoff||signal.aborted||!current())return {values,errors};
  const known=observations&&!observations.error&&Date.parse(observations.as_of)===Date.parse(cutoff)
    ?observations.historical_research:null;
  const tasks=[['4h','fourHour'],['1d','daily']].map(async([timeframe,key])=>{
    const view=prices?.find((p)=>p.series?.asset===asset&&p.series?.product===product&&p.series?.timeframe===timeframe);
    if(!view?.snapshot||view.status!=='ready')return;
    const prior=known?.status==='ready'?known.prices?.find((p)=>p.series?.asset===asset&&p.series?.product===product&&p.series?.timeframe===timeframe)?.snapshot:null;
    try {
      const value=await api(`/research/classic-models/${asset}`,{signal,params:{product,timeframe,snapshot_id:view.snapshot.snapshot_id,as_of:cutoff,
        ...(prior?{previous_snapshot_id:prior.snapshot_id,previous_as_of:known.as_of}:{})},force:false,ttl:3600});
      if(signal.aborted||!current())return;
      if(value===null)return; // An unavailable transport projection adds no market conclusion.
      if(value?.schema_version!=='research-classic-model-comparison-v1'||Date.parse(value.as_of)!==Date.parse(cutoff)
        ||value.current?.classic?.snapshot_id!==view.snapshot.snapshot_id)throw new Error('Model scope mismatch');
      values[key]=value;
    }catch(error){if(error?.name!=='AbortError')errors[key]=true;}
  });
  await Promise.allSettled(tasks);
  return {values,errors};
}
