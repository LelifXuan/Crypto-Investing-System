// New entry preserves all ten original v17 source modules for old captures.
import { researchReading as previousReading, compareDecimal } from "./reasoning.js";
import { applyPrimaryContext, classifyPrimarySystems } from "./primary_context.js";
import { describeSituationTransition } from "./situation_transitions.js";

export { compareDecimal };
export const REASONING_VERSION = "research-reading-v18";

function comparePrimary(state, changes) {
  if (changes.status === "unavailable") return changes;
  const h = state.observations.historical_research, added = [];
  for (const timeframe of ["4h", "1d"]) {
    const before = classifyPrimarySystems(h.prices.find((p) => p.series.timeframe === timeframe)?.trend_systems);
    const after = classifyPrimarySystems(state.data.prices.find((p) => p.series.timeframe === timeframe && p.series.asset === state.asset && p.series.product === state.product)?.trend_systems);
    if (before.ema === after.ema && before.vegas === after.vegas) continue;
    const known = before.known && after.known;
    const kind = changes.input_basis_changed ? "input_basis_changed" : known ? "changed" : "coverage_changed";
    const label = timeframe === "4h" ? "4H主系统状态" : "日线主系统状态";
    added.push({ group: `primary_${timeframe}`, label, kind,
      before: { ema: before.ema, vegas: before.vegas }, after: { ema: after.ema, vegas: after.vegas },
      knownFeaturesChanged: kind === "changed" ? ["ema", "vegas"].filter((k) => before[k] !== after[k]) : [],
      coverageFeaturesChanged: kind === "coverage_changed" ? ["ema", "vegas"].filter((k) => before[k] !== after[k]) : [],
      text: kind === "changed" ? `${label}由“${before.title}”变为“${after.title}”，只确认排列变化，不能据此声称通道已经收敛或反转。`
        : kind === "coverage_changed" ? `${label}可用覆盖改变，不作为新的市场方向。`
          : `${label}的输入基础发生变化，不能把差异直接解释为本根市场转换。` });
  }
  if (!added.length) return changes;
  const meaningful = added.find((r) => r.kind === "changed");
  return { ...changes, changes: [...changes.changes, ...added],
    change: meaningful && ["continued", "coverage_changed"].includes(changes.change) ? "conditions_changed" : changes.change,
    summary: [meaningful?.text, changes.summary].filter(Boolean).join(" "),
    comparison_key: JSON.stringify([changes.comparison_key, added]) };
}

export function researchReading(state, options = {}) {
  const reading = previousReading(state, { ...options, withoutHistory: true });
  reading.version = REASONING_VERSION;
  applyPrimaryContext(reading, state);
  if (!options.withoutHistory) {
    reading.scenarioChanges = comparePrimary(state, describeSituationTransition(state, reading, researchReading));
    reading.inputIds = [...new Set([...reading.inputIds, ...reading.scenarioChanges.references])];
    const change = reading.scenarioChanges;
    if (change.status !== "unavailable") {
      reading.reasons=reading.reasons.filter((r)=>r.id !== "condition_change");
      reading.reasons.push({ id: "scenario_change", label: "整段情景与主要矛盾的变化",
      text: `此前：${change.previous.title}；当前：${change.current.title}。${change.summary} 按同一套当前规则重建收盘前已知输入，不是过去保存的判断。`, refs: change.references, time: state.data?.generated_at });
    }
  }
  return reading;
}
