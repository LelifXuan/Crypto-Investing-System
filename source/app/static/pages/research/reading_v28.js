// EMA arrangement and price-position evidence follow each published price formula.
import {researchReading as priorReading,compareDecimal} from "./reading_v26.js";
import {expandReadingInputs} from "./capture_v5.js";
import {applyFomcHistory} from "./fomc_history.js";
export {compareDecimal};
export const REASONING_VERSION = "research-reading-v28";
export function researchReading(state,options={}) {
  state=expandReadingInputs(state);
  const reading=priorReading(state,options);
  reading.version=REASONING_VERSION;
  return applyFomcHistory(state,reading);
}
