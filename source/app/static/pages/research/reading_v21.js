// Versioned macro wrapper; all original v20 modules stay byte-for-byte exact.
import { researchReading as priorReading, compareDecimal } from "./reading_v20.js";
import { classifyMacroReleases, calendarAfterKnownReleases, macroContextText, macroMicros } from "./macro_release_context.js";
import { classifyPrimarySystems } from "./primary_context.js";
import { horizonHierarchy } from "./horizons.js";
import { describeSituationTransition } from "./situation_transitions.js";

export { compareDecimal };
export const REASONING_VERSION = "research-reading-v21";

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
  const macro=classifyMacroReleases(state),context=macroContextText(state,macro);
  const reading=priorReading(calendarAfterKnownReleases(state,macro),{...options,withoutHistory:true});
  reading.version=REASONING_VERSION;reading.macroReleases=macro;
  reading.macroTakeaway=context.summary;
  reading.macroContextTakeaway=[macro.summary,context.policySummary].filter(Boolean).join(' ');
  reading.reasons=reading.reasons.filter(r=>!['macro_observations','macro_calendar'].includes(r.id));
  if(context.details)reading.reasons.push({id:'macro_releases',label:'宏观公布、所存预期与价格反应',text:context.details,refs:context.references,time:state.data?.generated_at});
  reading.inputIds=[...new Set([...reading.inputIds,...context.references])];
  const waiting=macro.events.find(e=>e.availability==='observed'&&e.actualMetrics.length&&e.fourHourWindow==='not_yet_closed');
  if(waiting&&reading.availability==='published'&&!['structure_conflict','setup_invalidated','trend_structure_challenged'].includes(reading.situation?.id)){
    reading.next=`等待${waiting.release.toUpperCase()}公告后首个4H收盘，再核验原结构条件。`;
    reading.situation.next=reading.next;reading.situation.nextCheck={kind:'event',text:reading.next};
  }
  if(!options.withoutHistory){
    const historical=(previous,options)=>{
      const read=state.macroReleases,frame=read?.previous;
      const current=macroMicros(previous.data?.generated_at)===macroMicros(state.data?.generated_at);
      const macroReleases=current?read:frame?{...read,current:frame,previous:null,change_kind:'not_compared'}:null;
      return researchReading({...previous,macroReleases,macroReleasesError:Boolean(state.macroReleasesError)},options);
    };
    reading.scenarioChanges=compareHorizons(state,reading,comparePrimary(state,describeSituationTransition(state,reading,historical)));
    reading.inputIds=[...new Set([...reading.inputIds,...reading.scenarioChanges.references])];
    const change=reading.scenarioChanges;
    if(change.status!=='unavailable'){
      reading.reasons=reading.reasons.filter(r=>!['condition_change','scenario_change'].includes(r.id));
      reading.reasons.push({id:'scenario_change',label:'同规则历史输入重算',text:`此前：${change.previous.title}；当前：${change.current.title}。${change.summary}`,refs:change.references,time:state.data?.generated_at});
    }
  }
  return reading;
}
