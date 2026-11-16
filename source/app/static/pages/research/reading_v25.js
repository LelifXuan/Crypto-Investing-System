// Additive v25. All twenty-four archived v24 module bytes remain unchanged.
import { researchReading as priorReading, compareDecimal } from "./reading_v24.js";
import { expandReadingInputs } from "./capture_v3.js";
import { classifyCompression } from "./compression_context.js";
export { compareDecimal };
export const REASONING_VERSION = "research-reading-v25";
export function researchReading(state,options={}){
  state=expandReadingInputs(state);
  const reading=priorReading(state,options),context=classifyCompression(state);
  reading.version=REASONING_VERSION;reading.compressionContext=context;
  reading.inputIds=[...new Set([...reading.inputIds,...context.references])];
  reading.reasons.push({id:'compression',label:'区间、波动、成交与冻结箱体',text:context.summary,refs:context.references,time:state.data?.generated_at});
  return reading;
}
