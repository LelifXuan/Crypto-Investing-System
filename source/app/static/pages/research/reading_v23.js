// v22 and its twenty modules remain exact for previously saved readings.
import { researchReading as priorReading, compareDecimal } from "./reading_v22.js";
import { classifyDivergenceContext } from "./divergence_context.js";
export { compareDecimal };
export const REASONING_VERSION = "research-reading-v23";
export function researchReading(state,options={}){
  const reading=priorReading(state,options);
  reading.version=REASONING_VERSION;
  const context=classifyDivergenceContext(state,reading.horizonContext);
  reading.divergenceContext=context;
  reading.inputIds=[...new Set([...reading.inputIds,...context.references])];
  if(context.summary)reading.reasons.push({id:'divergence',label:'背离、位置与价格验证',text:context.summary,refs:context.references,time:state.data?.generated_at});
  return reading;
}
