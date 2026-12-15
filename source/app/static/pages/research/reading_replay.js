// Only server-archived, code-owned pure modules enter this disposable worker.
// No current market requests or current-rule substitutions during replay.
export function canonical(value) {
  if (Array.isArray(value)) return `[${value.map((item)=>canonical(item === undefined ? null : item)).join(",")}]`;
  if (value && typeof value === "object") return `{${Object.keys(value).filter((k)=>value[k] !== undefined).sort().map((k)=>`${JSON.stringify(k)}:${canonical(value[k])}`).join(",")}}`;
  return JSON.stringify(value);
}

export function replayReading(rules, inputs, {signal, timeout=5000}={}) {
  const urls=[];
  let worker=null, timer=null, done=false;
  const moduleURL=(text)=>{const url=URL.createObjectURL(new Blob([text],{type:"text/javascript"}));urls.push(url);return url;};
  return new Promise((resolve,reject)=>{
    const finish=(error,value)=>{
      if (done) return;done=true;clearTimeout(timer);worker?.terminate();
      urls.forEach((url)=>URL.revokeObjectURL(url));signal?.removeEventListener("abort",abort);
      if (error) reject(error);else resolve(value);
    };
    const abort=()=>finish(new DOMException("Reading replay aborted","AbortError"));
    if (signal?.aborted) {abort();return;}
    signal?.addEventListener("abort",abort,{once:true});
    try {
      const emaVersion=rules?.reader_version === "research-reading-v28";
      const fomcVersion=emaVersion || rules?.reader_version === "research-reading-v27";
      const fomcEntry=emaVersion ? "reading_v28.js" : "reading_v27.js";
      const priorVersion=fomcVersion ? "research-reading-v26" : rules?.reader_version;
      const participationVersion=priorVersion === "research-reading-v26";
      const compressionVersion=["research-reading-v25","research-reading-v26"].includes(priorVersion);
      const evolutionVersion=["research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const divergenceVersion=["research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const dynamicVersion=["research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const macroVersion=["research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const modelVersion=["research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const horizonVersion=["research-reading-v19","research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const primaryVersion=["research-reading-v18","research-reading-v19","research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const contextVersion=["research-reading-v17","research-reading-v18","research-reading-v19","research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const classicVersion=["research-reading-v16","research-reading-v17","research-reading-v18","research-reading-v19","research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const momentumVersion=["research-reading-v15","research-reading-v16","research-reading-v17","research-reading-v18","research-reading-v19","research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const scenarioVersion=["research-reading-v14","research-reading-v15","research-reading-v16","research-reading-v17","research-reading-v18","research-reading-v19","research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const conditionVersion=["research-reading-v13","research-reading-v14","research-reading-v15","research-reading-v16","research-reading-v17","research-reading-v18","research-reading-v19","research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      const situationVersion=["research-reading-v11","research-reading-v12","research-reading-v13","research-reading-v14","research-reading-v15","research-reading-v16","research-reading-v17","research-reading-v18","research-reading-v19","research-reading-v20","research-reading-v21","research-reading-v22","research-reading-v23","research-reading-v24","research-reading-v25","research-reading-v26"].includes(priorVersion);
      let expected=divergenceVersion ? "classic.js,condition_transitions.js,divergence_context.js,dynamic_horizons.js,horizons.js,indicator_context.js,macro_release_context.js,model.js,model_context.js,momentum.js,observations.js,primary_context.js,reading_v18.js,reading_v19.js,reading_v20.js,reading_v21.js,reading_v22.js,reading_v23.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js" : dynamicVersion ? "classic.js,condition_transitions.js,dynamic_horizons.js,horizons.js,indicator_context.js,macro_release_context.js,model.js,model_context.js,momentum.js,observations.js,primary_context.js,reading_v18.js,reading_v19.js,reading_v20.js,reading_v21.js,reading_v22.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js" : macroVersion ? "classic.js,condition_transitions.js,horizons.js,indicator_context.js,macro_release_context.js,model.js,model_context.js,momentum.js,observations.js,primary_context.js,reading_v18.js,reading_v19.js,reading_v20.js,reading_v21.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js"
        : modelVersion ? "classic.js,condition_transitions.js,horizons.js,indicator_context.js,model.js,model_context.js,momentum.js,observations.js,primary_context.js,reading_v18.js,reading_v19.js,reading_v20.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js"
        : horizonVersion ? "classic.js,condition_transitions.js,horizons.js,indicator_context.js,model.js,momentum.js,observations.js,primary_context.js,reading_v18.js,reading_v19.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js"
        : primaryVersion ? "classic.js,condition_transitions.js,indicator_context.js,model.js,momentum.js,observations.js,primary_context.js,reading_v18.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js"
        : contextVersion ? "classic.js,condition_transitions.js,indicator_context.js,model.js,momentum.js,observations.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js"
        : classicVersion ? "classic.js,condition_transitions.js,model.js,momentum.js,observations.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js"
        : momentumVersion ? "condition_transitions.js,model.js,momentum.js,observations.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js"
        : scenarioVersion ? "condition_transitions.js,model.js,observations.js,reasoning.js,situation_inputs.js,situation_transitions.js,situations.js"
        : conditionVersion ? "condition_transitions.js,model.js,observations.js,reasoning.js,situation_inputs.js,situations.js"
        : situationVersion ? "model.js,observations.js,reasoning.js,situation_inputs.js,situations.js" : "model.js,observations.js,reasoning.js";
      if(evolutionVersion) expected=[...expected.split(","),"evolution_context.js","reading_v24.js"].sort().join(",");
      if(compressionVersion) expected=[...expected.split(","),"capture_v3.js","compression_context.js","reading_v25.js"].sort().join(",");
      if(participationVersion) expected=[...expected.split(","),"capture_v4.js","participation_context.js","reading_v26.js"].sort().join(",");
      if(fomcVersion) expected=[...expected.split(","),"capture_v5.js","fomc_history.js",fomcEntry].sort().join(",");
      if (!rules || Object.keys(rules.files).sort().join(",") !== expected) throw new Error("Archived rule graph invalid");
      const model=moduleURL(rules.files["model.js"]);
      const link=(source,name,url)=>source.replace(new RegExp(`(["'])\\./${name}\\.js\\1`,"g"),JSON.stringify(url));
      const observations=moduleURL(link(rules.files["observations.js"],"model",model));
      const momentum=momentumVersion ? moduleURL(rules.files["momentum.js"]) : null;
      const classic=classicVersion ? moduleURL(rules.files["classic.js"]) : null;
      const context=contextVersion ? moduleURL(rules.files["indicator_context.js"]) : null;
      let source=link(link(rules.files["reasoning.js"],"model",model),"observations",observations);
      if(situationVersion) {
        let situationSource=momentum ? link(rules.files["situations.js"],"momentum",momentum) : rules.files["situations.js"];
        if (classic) situationSource=link(situationSource,"classic",classic);
        if (context) situationSource=link(situationSource,"indicator_context",context);
        const situations=moduleURL(situationSource);
        let inputSource=link(link(rules.files["situation_inputs.js"],"model",model),"observations",observations);
        if(momentum) inputSource=link(inputSource,"momentum",momentum);
        if(classic) inputSource=link(inputSource,"classic",classic);
        if(context) inputSource=link(inputSource,"indicator_context",context);
        const inputs=moduleURL(inputSource);
        source=link(link(source,"situations",situations),"situation_inputs",inputs);
        if(conditionVersion) {
          const conditions=link(rules.files["condition_transitions.js"],"situations",situations);
          source=link(source,"condition_transitions",moduleURL(emaVersion ? link(conditions,"model",model) : conditions));
        }
      }
      let transitions=null;
      if(scenarioVersion) {
        let transitionSource=momentum ? link(rules.files["situation_transitions.js"],"momentum",momentum) : rules.files["situation_transitions.js"];
        if(context) transitionSource=link(transitionSource,"indicator_context",context);
        transitions=moduleURL(transitionSource);
        source=link(source,"situation_transitions",transitions);
      }
      let reasoning=moduleURL(source);
      let primary=null,horizons=null,macro=null;
      if(primaryVersion) {
        primary=moduleURL(link(rules.files["primary_context.js"],"model",model));
        const entry=link(link(link(rules.files["reading_v18.js"],"reasoning",reasoning),"primary_context",primary),"situation_transitions",transitions);
        reasoning=moduleURL(entry);
        if(horizonVersion) {
          horizons=moduleURL(link(link(rules.files["horizons.js"],"model",model),"primary_context",primary));
          reasoning=moduleURL(link(link(link(rules.files["reading_v19.js"],"reading_v18",reasoning),"horizons",horizons),"situation_transitions",transitions));
        }
      }
      if(modelVersion) reasoning=moduleURL(link(link(rules.files["reading_v20.js"],"reading_v19",reasoning),"model_context",moduleURL(rules.files["model_context.js"])));
      if(macroVersion) {
        let entry=link(rules.files["reading_v21.js"],"reading_v20",reasoning);
        macro=moduleURL(rules.files["macro_release_context.js"]);
        entry=link(entry,"macro_release_context",macro);
        entry=link(link(link(entry,"primary_context",primary),"horizons",horizons),"situation_transitions",transitions);
        reasoning=moduleURL(entry);
      }
      if(dynamicVersion) {
        const dynamic=moduleURL(link(rules.files["dynamic_horizons.js"],"horizons",horizons));
        let entry=link(rules.files["reading_v22.js"],"reading_v21",reasoning);
        entry=link(link(entry,"dynamic_horizons",dynamic),"macro_release_context",macro);
        entry=link(link(link(entry,"primary_context",primary),"horizons",horizons),"situation_transitions",transitions);
        reasoning=moduleURL(entry);
      }
      if(divergenceVersion) reasoning=moduleURL(link(link(rules.files["reading_v23.js"],"reading_v22",reasoning),"divergence_context",moduleURL(link(rules.files["divergence_context.js"],"macro_release_context",macro))));
      let evolution=null;
      if(evolutionVersion){
        evolution=moduleURL(link(rules.files["evolution_context.js"],"macro_release_context",macro));
        reasoning=moduleURL(link(link(rules.files["reading_v24.js"],"reading_v23",reasoning),"evolution_context",evolution));
      }
      let capture=null;
      if(compressionVersion){
        capture=moduleURL(link(rules.files["capture_v3.js"],"evolution_context",evolution));
        const compression=moduleURL(link(rules.files["compression_context.js"],"macro_release_context",macro));
        reasoning=moduleURL(link(link(link(rules.files["reading_v25.js"],"reading_v24",reasoning),"capture_v3",capture),"compression_context",compression));
      }
      let participationCodec=null;
      if(participationVersion){
        const codec=moduleURL(link(link(rules.files["capture_v4.js"],"evolution_context",evolution),"capture_v3",capture));
        participationCodec=codec;
        const participation=moduleURL(link(rules.files["participation_context.js"],"macro_release_context",macro));
        reasoning=moduleURL(link(link(link(rules.files["reading_v26.js"],"reading_v25",reasoning),"capture_v4",codec),"participation_context",participation));
      }
      if(fomcVersion){
        const codec=moduleURL(link(link(rules.files["capture_v5.js"],"evolution_context",evolution),"capture_v4",participationCodec));
        const policy=moduleURL(link(rules.files["fomc_history.js"],"macro_release_context",macro));
        reasoning=moduleURL(link(link(link(rules.files[fomcEntry],"reading_v26",reasoning),"capture_v5",codec),"fomc_history",policy));
      }
      const boot=moduleURL(`import {researchReading,REASONING_VERSION} from ${JSON.stringify(reasoning)};onmessage=({data})=>{try{postMessage({version:REASONING_VERSION,output:researchReading(data)});}catch{postMessage({error:true});}};`);
      worker=new Worker(boot,{type:"module",name:"archived-research-reading"});
      worker.onmessage=({data})=>data?.error || data?.version !== rules.reader_version ? finish(new Error("Archived reading computation failed")) : finish(null,data.output);
      worker.onerror=(event)=>{event.preventDefault();finish(new Error("Archived reading module unavailable"));};
      timer=setTimeout(()=>finish(new Error("Archived reading computation timed out")),timeout);
      worker.postMessage(inputs);
    } catch(error) {finish(error);}
  });
}
