// Additive participation interpretation; the previous 27 module bytes stay exact.
import { researchReading as priorReading, compareDecimal } from "./reading_v25.js";
import { expandReadingInputs } from "./capture_v4.js";
import { classifyParticipation } from "./participation_context.js";
export { compareDecimal };
export const REASONING_VERSION = "research-reading-v26";
export function researchReading(state,options={}){
  state=expandReadingInputs(state);
  const reading=priorReading(state,options),context=classifyParticipation(state);
  reading.version=REASONING_VERSION;reading.participationContext=context;
  reading.inputIds=[...new Set([...reading.inputIds,...context.references])];
  reading.reasons.push({id:'participation',label:'同价格锚点的量能比较',text:context.summary,refs:context.references,time:state.data?.generated_at});
  return reading;
}
