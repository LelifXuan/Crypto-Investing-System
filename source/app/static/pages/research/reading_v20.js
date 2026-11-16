// The v19 fourteen-module graph remains exact for old saved readings.
import { researchReading as priorReading, compareDecimal } from "./reading_v19.js";
import { classifyClassicModelContext } from "./model_context.js";

export { compareDecimal };
export const REASONING_VERSION = "research-reading-v20";

export function researchReading(state, options = {}) {
  const reading = priorReading(state, options);
  reading.version = REASONING_VERSION;
  const models = classifyClassicModelContext(state);
  reading.modelChanges = models;
  if(models.summary) {
    const reason=reading.reasons.find((r)=>r.id==='classic');
    const refs=[...new Set([...models.fourHour.references,...models.daily.references])];
    if(reason){reason.text+=` 形态对照：${models.summary}`;reason.refs=[...new Set([...reason.refs,...refs])];}
    reading.inputIds=[...new Set([...reading.inputIds,...refs])];
  }
  return reading;
}
