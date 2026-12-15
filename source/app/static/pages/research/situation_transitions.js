// Compare complete, point-in-time inputs under ONE frozen reader. No fetching,
// mutation, score, probability, event emission or execution authority.
import { describeMomentumChange } from "./momentum.js";
import { describeIndicatorContextChange } from "./indicator_context.js";
export const SCENARIO_TRANSITION_VERSION="research-scenario-transition-v1";
const FOUR=14400000;
const clock=(value)=>typeof value === "string" ? Date.parse(value) : NaN;
const unknown=(value)=>value == null || value === "unknown" || value === "unavailable" || value === "level_only";
const eq=(a,b)=>JSON.stringify(a) === JSON.stringify(b);
const empty=(reason)=>({version:SCENARIO_TRANSITION_VERSION,scope:"same_rules_known_inputs_not_saved_decision",
  status:"unavailable",reason,change:"unknown",summary:"",changes:[],references:[]});

const sourceNames={coinglass:"coinglass",evidence:"evidence",liquidity:"liquidity",calendar:"calendar",
  onchain:"onchain",macroContext:"macro_context",ethStaking:"eth_staking",ethWithdrawals:"eth_withdrawals"};
function chart(view,technical) {
  const s=view?.snapshot;
  return s && technical ? {snapshot_id:s.snapshot_id,input_hash:s.analysis.input_hash,series:view.series,technical} : null;
}

function previousState(h) {
  const prices=h.prices.map((p)=>({series:p.series,status:p.status,snapshot:p.snapshot,trend_systems:p.trend_systems}));
  const four=prices.find((p)=>p.series.timeframe === "4h");
  const state={asset:h.asset,product:h.product,timeframe:"4h",data:{product:h.product,generated_at:h.as_of,prices},
    chart:chart(four,h.technical),observations:h.observations,observationsError:(h.source_errors || []).includes("observations"),priceReadError:false};
  for (const [name,key] of Object.entries(sourceNames)) {
    state[name]=h[key] ?? null;
    state[`${name}Error`]=(h.source_errors || []).includes(key);
  }
  return state;
}

// Each feature has an explicit finite meaning. Amount changes, new hashes,
// support-count changes and prose changes are not automatically a new state.
const specs=[
  ["trend","跨周期排列",["state","daily","fourHour"]],
  ["flow","主动成交与持仓参与",["state","participation","relation","supports"]],
  ["activity","成交额相对各自前20根均值",["state"]],
  ["volatility","同口径波动",["state"]],
  ["costs","费率支付方向与变化",["state","change"]],
  ["liquidation","已发生清算样本",["state","change"]],
  ["position","收盘相对各自短期EMA的位置",["state"]],
  ["etf","日度ETF背景",["state"]],
  ["calendar","已知事件窗口",["state","eventName","recent"]],
  ["liquidity","盘口与成交采样",["state","persistence","tapeSample"]],
  ["onchain","链上转移背景",["state","provisional"]],
  ["staking","质押协议阶段",["state"]],
  ["withdrawals","执行提款阶段",["state","sameWindow"]],
  ["supplyPlan","计划供给日历",["state","sameDay"]],
  ["buyback","单笔回购背景",["state"]],
  ["macro","宏观文档与预期背景",["state","recentPolicy","lateForecasts"]],
  ["vegas","规范VEGAS触轨参考",["state"]],
  ["fibonacci","规范自动Fib参考",["state"]],
  ["momentum4h","4H动量与收盘价波动",["rsiZone","rsiChange","macdLine","macdHistogram","macdMotion","bollPosition","bandwidthMotion"]],
  ["momentumDaily","日线动量与收盘价波动",["rsiZone","rsiChange","macdLine","macdHistogram","macdMotion","bollPosition","bandwidthMotion"]],
  ...["indicatorContext4h","indicatorContextDaily"].map((name)=>[name,name === "indicatorContext4h" ? "4H强度与量价参考" : "日线强度与量价参考",
    ["adxZone","adxChange","diSide","diMotion","vwap50Position","vwap100Position","vwap50Motion","vwap100Motion","obvBalance","obvPrice5","kdjBand","kdRelation","jRange","cciZone"]]),
];
const topGroups=new Set(["trend","flow","activity","volatility","costs","liquidation","position"]);
function finite(group,keys) {
  return Object.fromEntries(keys.map((key)=>[key,group?.[key] ?? null]));
}
function groupValue(situation,name) {
  if (["indicatorContext4h","indicatorContextDaily"].includes(name)) {
    const group=situation.groups?.indicatorContext?.[name === "indicatorContext4h" ? "fourHour" : "daily"];
    return group ? {...group,state:Object.values(group).some((v)=>v !== "unknown") ? "observed" : "unknown"} : null;
  }
  if (["momentum4h","momentumDaily"].includes(name)) {
    const group=situation.groups?.momentum?.[name === "momentum4h" ? "fourHour" : "daily"];
    return group ? {...group,state:Object.values(group).some((v)=>v !== "unknown") ? "observed" : "unknown"} : null;
  }
  return topGroups.has(name) ? situation.groups?.[name] : situation.groups?.background?.[name];
}
function isKnown(name,group) {
  if (!group || unknown(group.state)) return false;
  if (name === "trend") return ![group.daily,group.fourHour].some(unknown);
  return true;
}
function featureUnknown(name,key,value,group) {
  // A fully observed flow can fail to corroborate price. That is a known
  // relationship, not a missing source or missing comparison.
  if (name === "flow" && key === "supports" && group?.state === "observed") return false;
  if (name === "liquidity" && key === "persistence")
    return ["not_observed","history_unavailable","insufficient_samples","gapped"].includes(value) || unknown(value);
  if (name === "liquidity" && key === "tapeSample") return value !== true;
  if (name === "macro" && key === "recentPolicy" && group?.state === "forecast_observations_only") return true;
  if (name === "macro" && key === "lateForecasts" && group?.state === "policy_document_only") return true;
  return unknown(value);
}
function describe(name,label,kind,before,after,changed) {
  if (kind === "coverage_changed") return `${label}的可比覆盖发生变化，不能当作新出现的市场信号。`;
  if (["calendar","supplyPlan"].includes(name)) return `${label}随时间窗口推进，计划时刻经过不代表实际公布、卖出或风险已出清。`;
  if (name === "flow") return "主动成交与数量持仓的参与特征改变；需要结合价格验证，不能识别具体账户或保证走势延续。";
  if (name === "etf") return "日度ETF报告方向改变；这是日度背景，不能替代同一4H资金流或结构确认。";
  if (["staking","withdrawals","buyback"].includes(name)) return `${label}的观测改变，协议阶段或单笔金额不等于市场净买卖。`;
  if (name === "activity") return "成交额相对各自前20根均值的位置改变，不等于原始成交额环比增长或方向确认。";
  if (name === "costs") return "费率支付方向或同口径变化改变；缺少历史分布，不能据此确认拥挤。";
  if (name === "liquidation") return "已发生清算样本的侧别或变化改变，不能据此确认风险出清。";
  if (name === "volatility") return "相邻闭合窗口的波动状态改变，波动本身不提供多空方向。";
  if (name === "liquidity") return "盘口或近期成交的采样条件改变，不等于持续挂单或完整4H资金流。";
  if (["momentum4h","momentumDaily"].includes(name)) return describeMomentumChange(before,after,label,changed);
  if (["indicatorContext4h","indicatorContextDaily"].includes(name)) return describeIndicatorContextChange(before,after,label,changed);
  return `${label}的已知分类改变，具体触发与失效仍需独立核验。`;
}

export function compareSituationGroups(previous,current) {
  const changes=[];
  for (const [name,label,keys] of specs) {
    const p=groupValue(previous,name),c=groupValue(current,name);
    const before=finite(p,keys),after=finite(c,keys),pk=isKnown(name,p),ck=isKnown(name,c);
    if (eq(before,after) || !pk && !ck) continue;
    const coverage=[],changed=[];
    for (const key of keys) {
      if (eq(before[key],after[key])) continue;
      if (!pk || !ck || name === "macro" && key === "state"
        || featureUnknown(name,key,before[key],p) || featureUnknown(name,key,after[key],c)) coverage.push(key);
      else changed.push(key);
    }
    const kind=changed.length ? (["calendar","supplyPlan"].includes(name) ? "clock_progress" : "changed") : "coverage_changed";
    changes.push({group:name,label,kind,before,after,knownFeaturesChanged:changed,coverageFeaturesChanged:coverage,text:describe(name,label,kind,before,after,changed)});
  }
  return changes;
}

function recordsFor(state,name) {
  if (["flow","costs","liquidation","etf"].includes(name)) {
    if (name === "flow") return [state.observations?.flow?.record].filter(Boolean);
    const metric=({costs:"funding",liquidation:"liquidation",etf:"etf"})[name];
    const paired=state.observations?.metrics?.find((m)=>m.slot === metric && m.availability === "ready" && m.status === "paired");
    return [paired?.after || state.coinglass?.sources?.find((s)=>s.metric === metric)?.record].filter(Boolean);
  }
  if (["onchain","staking","withdrawals"].includes(name)) return state[({onchain:"onchain",staking:"ethStaking",withdrawals:"ethWithdrawals"})[name]]?.records || [];
  if (["buyback","supplyPlan"].includes(name)) return state.evidence?.records || [];
  if (name === "macro") return (state.macroContext?.sources || []).flatMap((s)=>s.facts || []);
  return [];
}
function observationBasis(previous,current,name) {
  const p=recordsFor(previous,name),c=recordsFor(current,name);
  if (!p.length || !c.length) return null;
  const scope=(r)=>JSON.stringify([r.fact?.asset,r.fact?.source,r.fact?.metric,r.fact?.unit,r.fact?.formula_version,r.fact?.metadata?.scope]);
  const scopes=(rows)=>[...new Set(rows.map(scope))].sort();
  if (!eq(scopes(p),scopes(c))) return "scope_changed";
  const logical=(r)=>JSON.stringify([scope(r),clock(r.fact?.event_time),r.fact?.source_event_id]);
  if (c.some((r)=>p.some((old)=>logical(old) === logical(r) && old.fact_id !== r.fact_id))) return "data_revision";
  return null;
}

function overview(reading) {
  const s=reading.situation;
  return {id:s.id,title:reading.title,support:s.support,conflicts:s.conflicts,nextCheck:s.nextCheck};
}

// `read` is the same code-owned reader with recursion disabled, not arbitrary
// code from a request. It rebuilds both sides from their frozen wire inputs.
export function describeSituationTransition(state,reading,read) {
  const h=state.observations?.historical_research,c=state.observations?.condition_context;
  if (!h || !["ready","partial"].includes(h.status) || reading.availability !== "published" || state.observationsError) return empty("historical_inputs_unavailable");
  if (!Array.isArray(h.prices) || h.prices.length !== 2) return empty("historical_input_scope_invalid");
  const four=state.data?.prices?.find((p)=>p.series.asset === state.asset && p.series.product === state.product && p.series.timeframe === "4h");
  const day=state.data?.prices?.find((p)=>p.series.asset === state.asset && p.series.product === state.product && p.series.timeframe === "1d");
  const p4=h.prices?.find((p)=>p.series.timeframe === "4h"),pd=h.prices?.find((p)=>p.series.timeframe === "1d");
  if (h.schema_version !== "research-historical-inputs-v1" || h.asset !== state.asset || h.product !== state.product
    || h.current_snapshot_id !== four?.snapshot?.snapshot_id || h.current_day_snapshot_id !== day?.snapshot?.snapshot_id
    || clock(h.current_as_of) !== clock(state.data?.generated_at) || clock(h.as_of) !== four?.snapshot?.analysis?.event_time_ms-1
    || c?.historical?.status !== "ready" || !p4?.snapshot || !pd?.snapshot
    || four.snapshot.analysis.event_time_ms-p4.snapshot.analysis.event_time_ms !== FOUR
    || p4.snapshot.snapshot_id !== c.historical.four_hour?.source_snapshot_id
    || pd.snapshot.snapshot_id !== c.historical.daily?.source_snapshot_id
    || h.prices.some((p)=>p.series?.asset !== state.asset || p.series?.product !== state.product
      || !Number.isFinite(clock(p.snapshot?.published_at)) || clock(p.snapshot.published_at)>clock(h.as_of)
      || !Number.isFinite(clock(p.snapshot?.analysis?.available_at)) || clock(p.snapshot.analysis.available_at)>clock(h.as_of))) return empty("historical_input_scope_invalid");
  const oldState=previousState(h),newState={...state,timeframe:"4h",chart:chart(four,h.current_technical)};
  const previous=read(oldState,{withoutHistory:true,volatilityBaseline:h.volatility_baseline});
  const current=read(newState, {withoutHistory:true});
  if (previous.availability !== "published" || current.availability !== "published") return empty("research_inputs_not_comparable");
  const changes=compareSituationGroups(previous.situation,current.situation);
  for (const [name,label,keys] of specs) {
    if (!isKnown(name,groupValue(previous.situation,name)) || !isKnown(name,groupValue(current.situation,name))) continue;
    const basis=observationBasis(oldState,newState,name);if (!basis) continue;
    const existing=changes.find((x)=>x.group === name);
    const item=existing || {group:name,label,before:finite(groupValue(previous.situation,name),keys),after:finite(groupValue(current.situation,name),keys),knownFeaturesChanged:[],coverageFeaturesChanged:[]};
    item.kind=basis;item.text=basis === "data_revision" ? `${label}的同一报告或窗口记录被修订/重发，不能当作新出现的市场信号。` : `${label}的范围或口径不同，停止连续比较，不从差异推断方向。`;
    if (!existing) changes.push(item);
  }
  const price=reading.conditionChanges?.currentHistory;
  const basis=reading.conditionChanges?.knownInputs?.change;
  const basisChanged=["inputs_revised","input_window_changed"].includes(basis) || changes.some((x)=>["data_revision","scope_changed"].includes(x.kind));
  const events=["invalidated","challenged","advanced","emerged","retested"];
  const coverage=changes.some((x)=>x.kind === "coverage_changed" || x.coverageFeaturesChanged.length);
  const meaningful=changes.find((x)=>x.kind === "changed") || changes.find((x)=>x.kind === "clock_progress");
  let change=events.includes(price?.change) ? price.change : meaningful ? "conditions_changed" : coverage ? "coverage_changed" : "continued";
  if (basisChanged && !events.includes(price?.change)) change="input_basis_changed";
  const summary=[price?.text || "前后价格条件仍需核验。",meaningful?.text,
    coverage ? "部分差异来自证据覆盖变化。" : "",
    basisChanged ? "旧知情输入另有修订或窗口差异，不能把整段变化全归因本根行情。" : ""].filter(Boolean).join(" ");
  const references=[...new Set([...reading.inputIds,...previous.inputIds,...current.inputIds,
    ...(h.coinglass_attempt_ids || []),...(h.source_attempt_ids || [])])].sort();
  return {version:SCENARIO_TRANSITION_VERSION,scope:"same_rules_known_inputs_not_saved_decision",
    status:h.status === "partial" || coverage ? "partial" : "comparable",change,summary,changes,
    previous:overview(previous),current:overview(current),previous_as_of:h.as_of,current_as_of:h.current_as_of,
    input_basis_changed:basisChanged,references,
    comparison_key:JSON.stringify([SCENARIO_TRANSITION_VERSION,state.asset,state.product,p4.snapshot.snapshot_id,
      four.snapshot.snapshot_id,changes.map((x)=>[x.group,x.kind,x.before,x.after]),references])};
}
