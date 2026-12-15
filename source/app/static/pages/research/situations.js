// Discrete research classifications, independent of fetching, the DOM, accounts,
// and execution permissions. The adapter must validate source identity/clocks
// before supplying a current group. Unknown is never a market-neutral vote.
import { classifyMomentum, momentumConsequences } from "./momentum.js";
import { classifyClassic, classicConsequences } from "./classic.js";
import { classifyIndicatorContext, indicatorContextConsequences } from "./indicator_context.js";
export const SITUATION_VERSION = "research-situations-v5";
const directions = ["up", "down", "mixed", "unknown"];
const phases = ["unbroken", "breakout", "retest", "held", "invalidated", "unknown"];
const sign = (value) => Number.isInteger(value) && [-1, 0, 1].includes(value);
const direction = (value) => directions.includes(value) ? value : "unknown";
const phase = (value) => phases.includes(value) ? value : "unknown";
const directional = (value) => ["up", "down"].includes(value);
const sideLabel = (side) => side === "long" ? "多头" : "空头";
const opposite = (value) => value === "up" ? "down" : value === "down" ? "up" : "unknown";

export function classifyTrend(group) {
  if (group?.availability !== "current") return {state:"unknown", daily:"unknown", fourHour:"unknown", focus:"unknown"};
  const daily = direction(group.daily), fourHour = direction(group.fourHour);
  const state = daily === "unknown" || fourHour === "unknown" ? "incomplete"
    : directional(daily) && daily === fourHour ? "aligned"
      : directional(daily) && fourHour === opposite(daily) ? "counter_daily"
        : directional(daily) ? "timing_unresolved"
          : directional(fourHour) ? "daily_unresolved" : "transition";
  return {state, daily, fourHour, focus:directional(fourHour) ? fourHour : directional(daily) ? daily : "unknown"};
}

export function classifyFlow(group) {
  const empty = {state:"unknown", participation:"unknown", relation:"unknown", supports:"unknown", text:"", conflict:""};
  if (group?.availability !== "current" || ![group.price, group.spot, group.swap, group.oi].every(sign)) return empty;
  const {price, spot, swap, oi} = group;
  let participation = "unresolved", text = "主动成交与持仓变化尚不能区分主要参与方式。";
  // These are conditional explanations, never identification of position owners.
  if (price === 1 && swap === 1 && oi === -1) {
    participation = "short_covering_candidate"; text = "上涨伴随主动买入占优、持仓收缩，符合空头回补参与的解释；新增趋势尚待验证。";
  } else if (price === -1 && swap === -1 && oi === -1) {
    participation = "long_exit_candidate"; text = "下跌伴随主动卖出占优、持仓收缩，符合多头退出参与的解释；不能认定卖压出清。";
  } else if (price === 1 && swap === 1 && oi === 1) {
    participation = "buy_expansion_candidate"; text = "上涨伴随主动买入占优及持仓扩张，符合主动买方增仓参与的解释。";
  } else if (price === -1 && swap === -1 && oi === 1) {
    participation = "sell_expansion_candidate"; text = "下跌伴随主动卖出占优及持仓扩张，符合主动卖方增仓参与的解释。";
  } else if (price >= 0 && swap === -1) {
    participation = "buy_absorption_candidate"; text = "主动卖出占优但价格没有下跌，可能存在被动买盘承接；需要后续价格验证。";
  } else if (price <= 0 && swap === 1) {
    participation = "sell_absorption_candidate"; text = "主动买入占优但价格没有上涨，可能存在被动卖盘承接；需要后续价格验证。";
  }
  const relation = spot * swap === -1 ? "divergent" : spot !== 0 && spot === swap ? "aligned" : "one_or_both_balanced";
  const supports = relation === "aligned" && price === spot ? (price === 1 ? "up" : "down") : "unknown";
  const conflict = relation === "divergent" ? "现货与合约主动成交方向相反，资金参与尚未形成双市场一致。"
    : participation.includes("absorption") ? "价格与合约主动成交方向不一致，不能直接按成交方向推断走势。" : "";
  return {state:"observed", participation, relation, supports, text, conflict};
}

export function classifyActivity(group) {
  if (group?.availability !== "current") return {state:"unknown", text:""};
  // ratioToPrior20 is the sign of (quote_volume_ratio_20 - 1), not
  // a hand-picked high/low quantile and not a change in trading direction.
  if (!sign(group.ratioToPrior20)) return {state:"unknown", text:""};
  return {state:group.ratioToPrior20 > 0 ? "above_prior_mean" : group.ratioToPrior20 < 0 ? "below_prior_mean" : "at_prior_mean",
    text:group.ratioToPrior20 > 0 ? "本根成交额高于此前20根均值。" : group.ratioToPrior20 < 0 ? "本根成交额低于此前20根均值。" : "本根成交额与此前20根均值相同。"};
}

export function classifyVolatility(group) {
  if (group?.availability !== "current") return {state:"unknown", text:""};
  // A level alone cannot establish volatility expansion or contraction.
  if (group.comparison === "adjacent_closed" && sign(group.change)) {
    return {state:group.change > 0 ? "expanding" : group.change < 0 ? "contracting" : "unchanged",
      text:group.change > 0 ? "同口径波动率较前一闭合窗口上升。" : group.change < 0 ? "同口径波动率较前一闭合窗口下降。" : "同口径波动率较前一闭合窗口相同。"};
  }
  return group.levelObserved === true ? {state:"level_only", text:"已有波动水平，缺少同口径前值，不能判断扩张或收缩。"} : {state:"unknown", text:""};
}

export function classifyCosts(group) {
  if (group?.availability !== "current" || !sign(group.level) || group.change != null && !sign(group.change)) return {state:"unknown", text:""};
  const state = group.level > 0 ? "long_paying" : group.level < 0 ? "short_paying" : "zero_rate";
  const movement = group.change == null ? "前窗未能对照" : group.change > 0 ? "上升" : group.change < 0 ? "下降" : "未变";
  const level = group.level > 0 ? "当前正费率，对应多头支付方向" : group.level < 0 ? "当前负费率，对应空头支付方向" : "当前费率为零";
  return {state, change:group.change ?? null, crowding:"unknown", text:`费率${movement}，${level}；缺少历史分布，不能据此判定拥挤。`};
}

export function classifyLiquidations(group) {
  if (group?.availability !== "current" || !sign(group.side) || group.totalChange != null && !sign(group.totalChange)) return {state:"unknown", text:""};
  const state = group.reportedZero === true ? "reported_zero" : group.side > 0 ? "long_dominant" : group.side < 0 ? "short_dominant" : "balanced";
  const label = ({reported_zero:"样本报告清算金额为零", long_dominant:"已发生清算以多头为主", short_dominant:"已发生清算以空头为主", balanced:"所报多空清算金额相同"})[state];
  return {state, change:group.totalChange ?? null, text:`${label}；${group.totalChange == null ? "总额缺少同口径前窗对照" : `总额较前窗${group.totalChange > 0 ? "增加" : group.totalChange < 0 ? "减少" : "相同"}`}，不能据此确认风险出清或未来方向。`};
}

export function classifyBackground(input={}) {
  const unknown=()=>({state:"unknown"});
  const groups=Object.fromEntries(["etf","calendar","liquidity","onchain","staking","withdrawals","supplyPlan","buyback","macro","vegas","fibonacci"].map((name)=>[name,unknown()]));
  const current=(name)=>input[name]?.availability === "current";
  if (current("etf") && sign(input.etf.direction)) groups.etf={state:input.etf.direction>0 ? "inflow_report" : input.etf.direction<0 ? "outflow_report" : "zero_report",scope:"daily_report_not_4h_flow"};
  if (current("calendar") && ["within_4h","date_only_today","release_unverified","upcoming","no_listed_event"].includes(input.calendar.state)) groups.calendar={state:input.calendar.state,
    eventName:["美国 CPI","美国 PPI","美国非农","FOMC"].includes(input.calendar.eventName) ? input.calendar.eventName : "宏观事件",recent:input.calendar.recent === true};
  if (current("liquidity")) {
    const book=["structure_stale","no_levels","outside_capture","within_capture"].includes(input.liquidity.book) ? input.liquidity.book : "unavailable";
    const tape=input.liquidity.tape === "partial_messages";
    if (book !== "unavailable" || tape) groups.liquidity={state:book !== "unavailable" ? book : "tape_sample_only",tapeSample:tape,persistence:["observed_samples","gapped","insufficient_samples","history_unavailable"].includes(input.liquidity.persistence) ? input.liquidity.persistence : "not_observed"};
  }
  if (current("onchain") && ["in_excess","out_excess","balanced"].includes(input.onchain.state) && input.onchain.retrospectiveLabels === true) groups.onchain={state:input.onchain.state,provisional:input.onchain.provisional === true,scope:"daily_transfers_retrospective_labels"};
  if (current("staking") && input.staking.state === "protocol_waiting_stages" && input.staking.sale === "not_observed") groups.staking={state:"waiting_not_sold"};
  if (current("withdrawals") && ["zero_window","executed_withdrawals"].includes(input.withdrawals.state) && input.withdrawals.sale === "not_observed") groups.withdrawals={state:input.withdrawals.state,sameWindow:input.withdrawals.sameWindow === true};
  if (current("supplyPlan") && input.supplyPlan.state === "planned_unlock") groups.supplyPlan={state:"planned_not_sellable",sameDay:input.supplyPlan.sameDay === true};
  if (current("buyback") && input.buyback.state === "single_gross_buyback") groups.buyback={state:"single_gross_not_daily_net"};
  const policy=input.macro?.policy?.availability === "current", forecasts=input.macro?.forecasts?.availability === "current";
  if (policy || forecasts) groups.macro={state:policy && forecasts ? "documents_and_forecasts" : policy ? "policy_document_only" : "forecast_observations_only",recentPolicy:policy && input.macro.policy.recent === true,
    lateForecasts:forecasts && Number.isSafeInteger(input.macro.forecasts.lateCount) && input.macro.forecasts.lateCount>0,actualConsensusPair:"unavailable"};
  if (current("vegas") && input.vegas.state === "channel_contact" && input.vegas.channels?.some((c)=>["fast","slow"].includes(c))) groups.vegas={state:"contact_not_reversal"};
  if (current("fibonacci") && ["price_reference","invalid_or_incomplete"].includes(input.fibonacci.state)) groups.fibonacci={state:input.fibonacci.state};
  return groups;
}

function structureState(group) {
  if (group?.availability !== "current") return {long:"unknown", short:"unknown"};
  return {long:phase(group.long), short:phase(group.short)};
}

// Precedence is explicit: availability -> conflicting structural observations
// -> latest failed/new episode -> retest -> breakout -> retained retest -> trend.
// Money/volume evidence modifies the explanation, never erases invalidation.
export function classifySituation(input = {}) {
  const availability = ["current", "missing", "stale", "unverified"].includes(input.availability) ? input.availability : "unverified";
  const empty = availability !== "current";
  const trend = classifyTrend(empty ? null : input.trend);
  const structure = structureState(empty ? null : input.structure);
  const flow = classifyFlow(empty ? null : input.flow);
  const activity = classifyActivity(empty ? null : input.activity);
  const volatility = classifyVolatility(empty ? null : input.volatility);
  const costs = classifyCosts(empty ? null : input.costs);
  const liquidation = classifyLiquidations(empty ? null : input.liquidation);
  const fastPeriod = input.position?.fastPeriod ?? 30;
  const relativeToFastEMA = input.position?.relativeToFastEMA ?? input.position?.relativeToEMA30;
  const position = !empty && input.position?.availability === "current" && sign(relativeToFastEMA)
    ? {state:({"1":"above", "-1":"below", "0":"at"})[String(relativeToFastEMA)]} : {state:"unknown"};
  const background=classifyBackground(empty ? {} : input.background);
  const momentum=classifyMomentum(empty ? null : input.momentum);
  const classic=classifyClassic(empty ? null : input.classic);
  const indicatorContext=classifyIndicatorContext(empty ? null : input.indicatorContext);
  const groups = {trend, structure, flow, activity, volatility, costs, liquidation, position, background,momentum,classic,indicatorContext};
  let id = "unresolved", title = "市场情景尚未收敛", explanation = "当前证据尚不能形成完整的趋势与时机解释。";
  let next = "先核验日线背景、4H排列和已确认结构边界。";
  const support = [], conflicts = [], alternatives = [];
  let observedSides = Object.entries(structure).filter(([,value]) => ["retest", "breakout"].includes(value));
  let failed = Object.entries(structure).filter(([,value]) => value === "invalidated");
  const held = Object.entries(structure).filter(([,value]) => value === "held");
  let episodeConflict = false;
  if (observedSides.length === 1 && failed.length === 1) {
    const observedAt = input.structure?.eventTimes?.[observedSides[0][0]];
    const failedAt = input.structure?.eventTimes?.[failed[0][0]];
    const comparable = [observedAt, failedAt].every((value)=>Number.isSafeInteger(value) && value > 0);
    if (comparable && observedAt > failedAt) failed = [];
    else if (comparable && failedAt > observedAt) observedSides = [];
    else episodeConflict = true;
  }
  if (empty) {
    id = `availability_${availability}`;
    title = availability === "stale" ? "保留上次证据，当前情景待更新" : "证据尚未齐备，情景待核验";
    explanation = "可用性问题不归类为震荡、中性或市场风险。";
    next = "先更新并核对当前市场与闭合窗口的已发布证据。";
  } else if (observedSides.length > 1 || episodeConflict) {
    id = "structure_conflict"; title = "多空结构观察存在冲突";
    conflicts.push("同一窗口报告相反方向的突破或复测，需核对锚点与发生顺序。");
    next = "先核验相反结构的确认时刻与失效记录，再选择当前有效情景。";
  } else if (failed.length) {
    id = "setup_invalidated"; title = `${failed.map(([side])=>sideLabel(side)).join("与")}原结构条件已失效`;
    explanation = "本轮结构计划需要重新核验；趋势或资金背景不能恢复已经失效的触发。";
    next = "核对原失效价与收盘记录；等待新的结构序列，不沿用旧入场条件。";
  } else if (observedSides.length) {
    const [side, value] = observedSides[0], observationDirection = side === "long" ? "up" : "down";
    const withDaily = trend.daily === observationDirection;
    id = value === "retest" ? "structure_retest" : "breakout_pending_retest";
    title = `${sideLabel(side)}${value === "retest" ? "结构复测条件出现" : "收盘突破，等待复测"}`;
    explanation = withDaily ? "该结构方向与日线排列一致，仍需核对其他证据与个人边界。"
      : directional(trend.daily) ? "该结构方向逆日线背景，属于反转研究，不能混作原趋势跟随。" : "日线背景尚未明确，先单独核验这段结构。";
    next = value === "retest" ? "核验本次复测是否保持，以及价格、成交与资金参与是否出现矛盾。" : "等待另一根闭合K线复测边界，突破本身不能自证复测成立。";
    support.push(`${sideLabel(side)}${value === "retest" ? "本根出现复测条件" : "收盘越过已确认锚点"}。`);
    if (directional(trend.fourHour) && trend.fourHour !== observationDirection) conflicts.push("结构观察方向与4H排列相反；结构观察不解除VEGAS方向过滤。");
    if (!withDaily && directional(trend.daily)) alternatives.push("也可能只是逆日线背景的短期运动，原趋势尚未被反转证据取代。");
  } else if (input.structure?.challenge === true) {
    id = "trend_structure_challenged"; title = "原趋势受到结构挑战，先重检假设";
    explanation = "价格已经越过原趋势相反侧的确认锚点，不能只凭长周期排列继续沿用原判断。";
    conflicts.push("趋势背景与当前结构位置发生冲突；资金背景不能抵消结构失守。");
    next = "核验原趋势失效边界，以及反向突破是否形成后续复测；先区分受挑战与已经反转。";
  } else if (held.length) {
    id = "prior_retest_held"; title = "此前复测仍保持，当前没有新触发";
    explanation = "保留有效结构与本根新机会是两件事，不能把旧复测当作再次入场依据。";
    next = "检查结构是否失守，并等待新的可核验条件。";
  } else if (trend.state === "aligned") {
    id = "trend_aligned_waiting_structure"; title = `日线与4H同向${trend.focus === "up" ? "偏多" : "偏空"}，时机待确认`;
    explanation = "趋势证据一致，但尚无本根有效结构触发；一致排列不等于当前价格适合入场。";
    next = "先核验该方向的结构突破、后续复测和相反侧失效边界。";
    support.push("日线与4H的EMA／VEGAS趋势组同向。");
    const pullingBack = trend.focus === "up" && position.state === "below" || trend.focus === "down" && position.state === "above";
    if (pullingBack) {
      id = "aligned_price_pullback";
      title = trend.focus === "up" ? `多头排列下，4H 价格回落 EMA${fastPeriod} 下方` : `空头排列下，4H 价格反弹 EMA${fastPeriod} 上方`;
      explanation = "价格位置与均线排列分开判断；价格逆向运动尚不能自动改写排列，也不等于入场条件成立。";
      conflicts.push(`趋势组仍同向，但价格处于EMA${fastPeriod}的相反一侧，需要结构确认恢复或失效。`);
    }
  } else if (trend.state === "counter_daily") {
    id = "counter_daily"; title = trend.daily === "up" ? "日线偏多，4H 偏空；回调与反转待区分" : "日线偏空，4H 偏多；反弹与反转待区分";
    explanation = "长期背景与当前运动方向相反，趋势跟随与反转假设需要各自验证。";
    conflicts.push("日线与4H方向相反，长周期判断不能代替当前入场时机。");
    alternatives.push("短期运动可能是原趋势中的调整，也可能发展为反转，结构证据决定下一步分类。");
    next = "核验4H恢复日线方向，或原趋势的关键结构被破坏；不要在两种假设间互换理由。";
  } else if (["timing_unresolved", "daily_unresolved"].includes(trend.state)) {
    id = trend.state; title = trend.state === "timing_unresolved" ? "日线有方向，4H时机尚未收敛" : "4H有方向，日线背景尚未收敛";
    next = "先解决跨周期分歧，再核验相应结构触发和失效。";
  } else if (trend.state === "transition") {
    id = "trend_transition"; title = "排列处于过渡，先观察结构边界";
    explanation = "均线纠缠说明趋势组未给出一致方向，不能据此认定存在箱体或三角形。";
  }
  if (!empty) {
    if (flow.conflict) conflicts.push(flow.conflict);
    if (directional(flow.supports) && directional(trend.focus)) {
      if (flow.supports === trend.focus) support.push("本窗价格与现货、合约主动成交方向一致；这是参与证据，不是独立趋势确认。");
      else conflicts.push("本窗价格与双市场主动成交方向同趋势组相反，需核验趋势是否受到挑战。");
    }
    if (observedSides.length && activity.state === "below_prior_mean") conflicts.push("结构条件出现，但本根成交额低于此前20根均值；延续仍需价格验证。");
    if (flow.participation === "short_covering_candidate") alternatives.push("本次上涨存在回补参与的可能，尚不能确认新增趋势需求的持续性。");
    if (flow.participation === "long_exit_candidate") alternatives.push("本次下跌可能伴随持仓退出，退出本身不证明底部或反转。");
    if (flow.participation === "buy_expansion_candidate" && costs.state === "long_paying" && costs.change === 1) alternatives.push("主动买入与持仓扩张同时出现，但多头费率成本也在上升；参与扩张不等于可持续需求或已确认拥挤。");
    if (flow.participation === "sell_expansion_candidate" && costs.state === "short_paying" && costs.change === -1) alternatives.push("主动卖出与持仓扩张同时出现，但空头费率支付方向加深；参与扩张不等于下跌能够持续或已确认拥挤。");
    if (flow.participation === "short_covering_candidate" && liquidation.state === "short_dominant") alternatives.push("样本空头清算与回补参与上涨的解释一致，但不能计算其因果份额或据此确认反转。");
    if (flow.participation === "long_exit_candidate" && liquidation.state === "long_dominant") alternatives.push("持仓收缩与样本多头清算同时存在，符合去杠杆参与的解释；结束仍需后续价格验证。");
    const etfDirection=background.etf.state === "inflow_report" ? "up" : background.etf.state === "outflow_report" ? "down" : "unknown";
    if (directional(etfDirection) && directional(trend.daily)) {
      if (etfDirection === trend.daily) support.push("ETF报告日资金方向与日线背景一致；日度背景不能替代4H结构确认。");
      else conflicts.push("ETF报告日资金方向与日线背景相反；这不是同一4H资金流，需分开核验持续性。");
    }
    if (background.onchain.state === "in_excess" && flow.state === "observed") alternatives.push(flow.supports === "up" ? "链上转入多于转出，但本窗双市场主动买入仍占优；转移记录不能直接替代卖出证据。" : "链上转入与本窗成交分属不同窗口和范围，不能证明是同一批币在卖出。");
    if (background.onchain.state === "out_excess" && directional(trend.daily)) alternatives.push("链上转出多于转入属于日度转移背景，不能自动解释为积累或抵消4H结构失效。");
    if (background.liquidity.state === "outside_capture" && observedSides.length) conflicts.push("结构关键位超出当前盘口采样范围，挂单证据尚不能佐证这次结构条件。");
    if (background.vegas.state === "contact_not_reversal") alternatives.push("本根触及VEGAS通道，只是潜在停滞或反转观察；仍须核验结构，不能解除原方向过滤。");
    if (background.fibonacci.state === "price_reference" && observedSides.length) support.push("已确认摆动提供Fib价位参考；价位与结构须共同核验，不作为额外独立确认。");
    if (background.supplyPlan.state === "planned_not_sellable" && background.supplyPlan.sameDay) alternatives.push("今日列有计划解锁，但领取、可售和实际卖压仍分开；不能把日期当作空头确认。");
    if (background.buyback.state === "single_gross_not_daily_net" && ["setup_invalidated","trend_structure_challenged"].includes(id)) alternatives.push("单笔回购只确认该笔事实，不能作为净买盘汇总或恢复已经受损的结构。");
    if (background.withdrawals.state === "executed_withdrawals" && background.withdrawals.sameWindow) alternatives.push("同一4H已发生执行提款，但后续交易所去向与卖出尚未观察，不为反向交易增加确认。");
    if (background.macro.recentPolicy) alternatives.push("近期政策文档已更新，但当前价格反应与实值/事前共识仍需独立核验，不能直接归因。");
    if (background.macro.lateForecasts) alternatives.push("部分网站预期是在计划时刻后首次观察，不能倒填为事前共识或用来计算当时超预期。");
  }
  const momentumEffects=momentumConsequences(momentum,{id,groups});
  const classicEffects=classicConsequences(classic,{id,groups});
  const contextEffects=indicatorContextConsequences(indicatorContext,{id,groups});
  conflicts.push(...classicEffects.conflicts);
  alternatives.push(...classicEffects.alternatives);
  conflicts.push(...momentumEffects.conflicts);
  alternatives.push(...momentumEffects.alternatives);
  conflicts.push(...contextEffects.conflicts);
  alternatives.push(...contextEffects.alternatives);
  let nextCheck={kind:empty ? "data" : "structure",text:next};
  if (classicEffects.next) nextCheck={kind:"structure",text:classicEffects.next+" "+next};
  const hardStructure=["structure_conflict","setup_invalidated","trend_structure_challenged"].includes(id);
  const event=background.calendar;
  if (!empty && !hardStructure && ["within_4h","date_only_today"].includes(event.state)) nextCheck={kind:"event",text:event.state === "date_only_today"
    ? `先核实今日 ${event.eventName} 的具体公布时刻，再核验原结构条件。`
    : `先核验 ${event.eventName} 公布后的实值来源与公布后首个4H收盘反应，再复核原结构条件。`};
  else if (!empty && !hardStructure && event.state === "release_unverified" && event.recent) nextCheck={kind:"event",text:`${event.eventName} 计划时刻刚过；先核验实际公布、事前共识与公告后的价格反应，不把时间经过当成已经出清。`};
  else if (!empty && !hardStructure && !["counter_daily","aligned_price_pullback","timing_unresolved","daily_unresolved","structure_retest","breakout_pending_retest"].includes(id) && flow.conflict) nextCheck={kind:"participation",text:flow.relation === "divergent" ? "先核验现货与合约主动成交的分歧能否收敛，并观察价格在结构边界的收盘表现。" : "先核验主动成交持续时价格是否仍被承接，再检查结构突破与复测。"};
  next=nextCheck.text;
  return {version:SITUATION_VERSION, availability, id, title, explanation, next,
    support, conflicts, alternatives, groups, nextCheck,
    boundary:"情景分类只解释已发布证据，不生成交易许可、仓位或胜率。"};
}
