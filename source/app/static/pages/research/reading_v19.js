// Versioned entry: all twelve v18 sources stay byte-for-byte replayable.
import { researchReading as previousReading, compareDecimal } from "./reading_v18.js";
import { applyHorizonHierarchy, horizonHierarchy } from "./horizons.js";
import { describeSituationTransition } from "./situation_transitions.js";

export { compareDecimal };
export const REASONING_VERSION = "research-reading-v19";

function compareHorizons(state,reading,change) {
  if (change.status === "unavailable") return change;
  const h = state.observations.historical_research;
  const previous = horizonHierarchy({asset:h.asset,product:h.product,
    data:{generated_at:h.as_of,prices:h.prices},observations:h.observations},
    {availability:"published",scenarios:[]});
  const added = [];
  for (let i=0;i<3;i++) {
    const before=previous.rows[i],after=reading.horizonContext.rows[i];
    const keys=["direction","vegas"].filter((k) => before[k] !== after[k]);
    if (!keys.length) continue;
    const coverage=keys.some((k) => before[k] === "unknown" || after[k] === "unknown");
    const kind=change.input_basis_changed ? "input_basis_changed" : coverage ? "coverage_changed" : "changed";
    const label=({"1w":"周线背景","1d":"日线波段","4h":"4H运动"})[after.timeframe];
    added.push({group:`horizon_${after.timeframe}`,label,kind,
      before:{direction:before.direction,vegas:before.vegas},after:{direction:after.direction,vegas:after.vegas},
      knownFeaturesChanged:kind === "changed" ? keys : [],coverageFeaturesChanged:kind === "coverage_changed" ? keys : [],
      text:kind === "changed" ? `${label}排列状态改变，重新核验主次与该周期结构。`
        : kind === "coverage_changed" ? `${label}覆盖改变。` : `${label}输入基础改变，暂停连续解释。`});
  }
  if (!added.length) return change;
  const meaningful=added.find((r) => r.kind === "changed");
  return {...change,changes:[...change.changes,...added],
    change:meaningful && ["continued","coverage_changed"].includes(change.change) ? "conditions_changed" : change.change,
    summary:[meaningful?.text,change.summary].filter(Boolean).join(" "),
    comparison_key:JSON.stringify([change.comparison_key,added])};
}

export function researchReading(state, options = {}) {
  const reading = previousReading(state,{...options,withoutHistory:true});
  reading.version = REASONING_VERSION;
  applyHorizonHierarchy(reading,state);
  if (!options.withoutHistory) {
    reading.scenarioChanges = compareHorizons(state,reading,describeSituationTransition(state,reading,researchReading));
    reading.inputIds = [...new Set([...reading.inputIds,...reading.scenarioChanges.references])];
    const change = reading.scenarioChanges;
    if (change.status !== "unavailable") {
      reading.reasons = reading.reasons.filter((r) => r.id !== "condition_change");
      reading.reasons.push({id:"scenario_change",label:"同规则历史输入重算",text:`此前：${change.previous.title}；当前：${change.current.title}。${change.summary}`,refs:change.references,time:state.data?.generated_at});
    }
  }
  return reading;
}
