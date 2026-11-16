// Additive v24: never rewrite the twenty-two archived v23 module bytes.
import { researchReading as priorReading, compareDecimal } from "./reading_v23.js";
import { classifyDivergenceEvolution, expandCaptureInputs } from "./evolution_context.js";
export { compareDecimal };
export const REASONING_VERSION = "research-reading-v24";
export function researchReading(state,options={}){
  state=expandCaptureInputs(state);
  const reading=priorReading(state,options);
  reading.version=REASONING_VERSION;
  const context=classifyDivergenceEvolution(state,reading.divergenceContext);
  reading.divergenceEvolutionContext=context;
  reading.inputIds=[...new Set([...reading.inputIds,...context.references])];
  if(context.summary)reading.reasons.push({id:'divergence-evolution',label:'周线触位与背离变化',text:context.summary,refs:context.references,time:state.data?.generated_at});
  return reading;
}
