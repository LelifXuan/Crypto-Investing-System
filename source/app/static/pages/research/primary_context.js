// Finite primary-system context. Different speeds are observed states, never
// missing evidence. Technical features share a price family, not extra votes.
import { priceView, researchProfile, systemsLabel } from "./model.js";

export const PRIMARY_CONTEXT_VERSION = "research-primary-context-v1";
const side = (value) => ({ bullish_alignment: "up", bearish_alignment: "down", mixed: "mixed" })[value] || "unknown";
const name = (value) => ({ up: "多头排列", down: "空头排列", mixed: "纠缠", unknown: "周期不足" })[value];
const trendCases = {
  "up:up": ["aligned_up", "EMA／VEGAS多头排列", "上涨背景一致，仍须区分回撤承接、追高与结构失效。"],
  "down:down": ["aligned_down", "EMA／VEGAS空头排列", "下跌背景一致，仍须区分反弹受阻、追空与结构失效。"],
  "up:down": ["rebound_in_bearish_background", "EMA多头排列，VEGAS空头排列", "快系统偏多，慢背景仍空；区分反弹与反转，保留VEGAS不看多的过滤。"],
  "down:up": ["pullback_in_bullish_background", "EMA空头排列，VEGAS多头排列", "快系统偏空，慢背景仍多；区分回调与反转，保留VEGAS不看空的过滤。"],
  "up:mixed": ["upside_transition", "EMA多头排列，VEGAS过渡", "先研究上行延续或通道处受阻，不要求慢通道先变为多头排列。"],
  "down:mixed": ["downside_transition", "EMA空头排列，VEGAS过渡", "先研究击穿通道延续或通道处企稳反转，不要求慢通道先变为空头排列。"],
  "mixed:up": ["fast_consolidation_in_uptrend", "EMA纠缠，VEGAS多头排列", "快系统整理、慢背景仍多；核验承接恢复与结构破坏，不能只等EMA重新排好。"],
  "mixed:down": ["fast_consolidation_in_downtrend", "EMA纠缠，VEGAS空头排列", "快系统整理、慢背景仍空；核验反弹受阻与结构收复，不能只等EMA重新排好。"],
  "mixed:mixed": ["two_system_transition", "快慢系统均处于过渡", "主系统尚无清晰方向，分别核验有效结构与参与方式，不把纠缠称为箱体或三角形。"],
};

export function classifyPrimarySystems(system) {
  const current = researchProfile(system)?.arrangement
    && system.confirmation_basis === "period_complete_arrangement" && system.history_contiguous === true;
  const ema = current && system.ema_maturity === "ready" ? side(system.ema_direction) : "unknown";
  const vegas = current && system.vegas_maturity === "ready" ? side(system.vegas_direction) : "unknown";
  const known = ![ema, vegas].includes("unknown");
  const row = known ? trendCases[`${ema}:${vegas}`] : null;
  return { version: PRIMARY_CONTEXT_VERSION, state: row?.[0] || "incomplete", ema, vegas,
    title: row?.[1] || "部分主系统周期不足", explanation: row?.[2] || "只保留已有排列观察，缺失通道不补成纠缠或方向。",
    known, filter: vegas === "up" ? "no_short" : vegas === "down" ? "no_long" : "none" };
}

export function primarySystemsLabel(view) {
  if (!researchProfile(view?.trend_systems)?.arrangement) return systemsLabel(view);
  const c = classifyPrimarySystems(view.trend_systems);
  return `EMA${researchProfile(view.trend_systems).periods.join("/")} ${name(c.ema)} · VEGAS（EMA12判定）${c.vegas === "mixed" ? "通道纠缠 / 过渡" : name(c.vegas)}${c.filter === "no_short" ? " · 不看空" : c.filter === "no_long" ? " · 不看多" : " · 延续与反转分别核验"}`;
}

function technicalContext(groups, direction) {
  const c = groups.indicatorContext?.fourHour || {}, m = groups.momentum?.fourHour || {};
  const up = direction === "up", position = up ? "above" : "below", opposite = up ? "below" : "above";
  const alignedVWAP = c.vwap50Position === position && c.vwap100Position === position;
  const opposedVWAP = c.vwap50Position === opposite && c.vwap100Position === opposite;
  const histogram = up ? "positive" : "negative", contrary = up ? "negative" : "positive";
  const alignedMACD = m.macdLine === histogram && m.macdHistogram === histogram;
  const opposedMACD = m.macdLine === contrary && m.macdHistogram === contrary;
  const known = [c.vwap50Position, c.vwap100Position, m.macdLine, m.macdHistogram]
    .some((v) => ["above", "at", "below", "positive", "negative", "zero"].includes(v));
  const state = !known ? "unknown" : alignedVWAP && alignedMACD ? "with"
    : opposedVWAP && opposedMACD ? "against" : (alignedVWAP && opposedMACD || opposedVWAP && alignedMACD) ? "conflicting" : "partial";
  const facts = [];
  if (alignedVWAP) facts.push(`收盘处于两条滚动VWAP的${up ? "上方" : "下方"}`);
  else if (opposedVWAP) facts.push(`收盘处于两条滚动VWAP的${up ? "下方" : "上方"}`);
  if (alignedMACD) facts.push(`MACD线与柱均在零轴${up ? "上" : "下"}`);
  else if (opposedMACD) facts.push(`MACD线与柱均在零轴${up ? "下" : "上"}`);
  else if (m.macdLine === "negative" && m.macdHistogram === "positive") facts.push("MACD线仍在负轴、柱已转正，更接近反弹修复观察，不能直接确认反转");
  else if (m.macdLine === "positive" && m.macdHistogram === "negative") facts.push("MACD线仍在正轴、柱已转负，更接近回落观察，不能直接确认反转");
  if (m.bandwidthMotion === "expanding" || m.bandwidthMotion === "expanding_from_zero") {
    const lower = ["lower_half", "at_lower", "below_lower"].includes(m.bollPosition);
    const upper = ["upper_half", "at_upper", "above_upper"].includes(m.bollPosition);
    if (lower || upper) facts.push(`BOLL扩张且收盘在${upper ? "上" : "下"}半区，留意该侧运动能否延续`);
  } else if (m.bandwidthMotion === "contracting") facts.push("BOLL带宽收缩，尚不能凭收缩预定突破方向");
  if (c.adxZone === "weak") facts.push("ADX低于20，已有排列与运动强度分开核验");
  else if (c.adxZone === "strong" && c.adxChange === "falling") facts.push("ADX仍强但在回落，强度下降本身不等于反转");
  return { state, text: facts.join("；") || "VWAP与动量对照尚未齐备", family: "same_price_volume_input" };
}

export function classifyPriceContext(groups) {
  const c = groups.indicatorContext?.fourHour || {}, m = groups.momentum?.fourHour || {};
  const above = c.vwap50Position === "above" && c.vwap100Position === "above";
  const below = c.vwap50Position === "below" && c.vwap100Position === "below";
  const up = m.macdLine === "positive" && m.macdHistogram === "positive";
  const down = m.macdLine === "negative" && m.macdHistogram === "negative";
  const repair = m.macdLine === "negative" && m.macdHistogram === "positive";
  const retreat = m.macdLine === "positive" && m.macdHistogram === "negative";
  const row = below && repair ? ["weak_position_repair", "量价位置仍弱，动量正在修复", "价格尚低于两条滚动VWAP，负轴正柱支持修复观察，尚不足以确认反转。"]
    : above && retreat ? ["strong_position_retreat", "量价位置仍强，动量正在回落", "价格尚高于两条滚动VWAP，正轴负柱说明回落压力，尚不足以确认下行反转。"]
    : above && up ? ["upside_price_agreement", "量价与动量同向偏强", "收盘高于两条滚动VWAP，MACD线与柱均为正；结构时机仍须单独核验。"]
    : below && down ? ["downside_price_agreement", "量价与动量同向偏弱", "收盘低于两条滚动VWAP，MACD线与柱均为负；结构时机仍须单独核验。"]
    : above && down || below && up ? ["position_momentum_conflict", "量价位置与动量方向分歧", "滚动量价位置与MACD零轴状态相反，分别核验延续与反转，不能靠增加指标数量消除矛盾。"]
    : [c.vwap50Position, c.vwap100Position, m.macdLine, m.macdHistogram].some((v) => ["above", "below", "at", "positive", "negative", "zero"].includes(v))
      ? ["partial_price_context", "量价背景尚未形成清晰配合", "保留已观察到的价位与动量，缺失或混合读数不补成中性，也不要求所有指标最终一致。"]
      : ["unknown", "量价背景待核验", "当前未取得可比的滚动量价与动量证据。"];
  return { state: row[0], title: row[1], text: row[2], family: "same_price_volume_input" };
}

function classifyPath(path, context, groups) {
  const direction = path.side === "long" ? "up" : "down";
  const blocked = path.status === "vegas_filtered";
  const phase = groups.structure?.[path.side] || "unknown";
  const technical = technicalContext(groups, direction), flow = groups.flow || {};
  const flowWith = flow.state === "observed" && flow.supports === direction;
  const flowAgainst = flow.state === "observed" && ["up", "down"].includes(flow.supports) && flow.supports !== direction;
  const structural = ["retest", "breakout", "held"].includes(phase);
  const invalidated = phase === "invalidated";
  const state = invalidated ? "invalidated" : blocked ? "vegas_filtered"
    : structural && flowWith ? "structure_and_participation"
    : structural ? "structure_observed"
    : technical.state === "with" && flowWith ? "price_and_participation"
    : flowWith && technical.state !== "against" && technical.state !== "conflicting" ? "participation_observed"
    : flowAgainst || technical.state === "against" || technical.state === "conflicting" ? "challenged"
    : "conditions_incomplete";
  const role = ["up", "down"].includes(context.ema) ? direction === context.ema ? "continuation" : "reversal" : "directional_probe";
  const title = role === "continuation" ? "EMA延续研究" : role === "reversal"
    ? context.vegas === direction ? "顺VEGAS的EMA修复研究" : "EMA反转研究" : "结构研究";
  const evidence = [technical.text, flow.state === "observed" ? flow.text : "同窗现货、合约主动成交与数量OI尚待核验"];
  if (flow.conflict) evidence.push(flow.conflict);
  if (flowAgainst) evidence.push("本窗双市场参与方向与该路径相反，结构观察仍需核验后续承接");
  if (["against","conflicting"].includes(technical.state)) evidence.push("滚动量价与动量尚不支持该路径，不能只凭一项结构观察忽略背景矛盾");
  if (invalidated) evidence.unshift("原结构条件已失效，其他指标不能恢复这次旧触发");
  else if (blocked) evidence.unshift("VEGAS完整排列的方向过滤仍生效；反向结构只作观察");
  else if (structural) evidence.unshift(phase === "retest" ? "本根已出现闭合结构复测条件" : phase === "held" ? "此前复测仍保持，当前不是新触发" : "收盘越界后仍待复测");
  return { ...path, label: blocked || invalidated ? path.label : `${title} · ${structural ? path.label : state === "price_and_participation" ? "量价参与有所支持，待结构" : "条件待核验"}`,
    research: { state, role, direction, technical, flow: flow.state === "observed" ? flowWith ? "with" : flowAgainst ? "against" : "divergent_or_balanced" : "unknown", evidence },
    next: path.next };
}

export function applyPrimaryContext(reading, state) {
  const four = priceView(state, state.asset, "4h"), day = priceView(state, state.asset, "1d");
  const current = classifyPrimarySystems(four?.trend_systems), daily = classifyPrimarySystems(day?.trend_systems);
  const group = { version: PRIMARY_CONTEXT_VERSION, availability: reading.availability === "published" ? "current" : "unavailable", fourHour: current, daily };
  reading.primaryContext = group;
  if (reading.availability !== "published") return reading;
  const situation = reading.situation, groups = situation.groups;
  group.priceContext = classifyPriceContext(groups);
  const originalLabels = reading.scenarios.map((path) => path.label);
  reading.scenarios = reading.scenarios.map((path) => classifyPath(path, current, groups));
  group.paths = reading.scenarios.map((p) => ({ side: p.side, ...p.research }));
  const hard = ["structure_conflict", "setup_invalidated", "trend_structure_challenged"].includes(situation.id);
  const newObservation = reading.scenarios.filter((p) => !["vegas_filtered", "invalidated"].includes(p.research.state)
    && groups.structure?.[p.side] === "retest");
  const supported = reading.scenarios.filter((p) => ["structure_and_participation", "price_and_participation", "participation_observed"].includes(p.research.state));
  const chosen = newObservation.length === 1 ? newObservation[0] : supported.length === 1 ? supported[0] : null;
  group.focus = chosen?.side || "unresolved";
  group.classification = hard ? "structure_priority" : chosen ? chosen.research.role === "reversal" ? "reversal_evidence" : chosen.research.role === "continuation" ? "continuation_evidence" : "directional_evidence" : "two_paths_unresolved";
  const reasons = reading.scenarios.map((p) => ({ id: `primary_path_${p.side}`, label: `${p.side === "long" ? "多头" : "空头"}路径的支持与矛盾`, text: p.research.evidence.join("；"), refs: reading.inputIds, time: four?.snapshot?.analysis?.event_time_ms }));
  reading.reasons = reading.reasons.map((r) => r.id === "trend" ? { ...r, text: `日线 ${primarySystemsLabel(day)}；4H ${primarySystemsLabel(four)}` } : r);
  reading.reasons.unshift({ id: "primary_context", label: "主系统状态与情景分支", text: `${current.explanation} ${daily.known ? `日线：${daily.title}。` : "日线部分主系统不足，保留缺口。"} 主系统不同步不等于数据不足；同源技术指标合并解释，不增加独立方向票。`, refs: reading.inputIds, time: four?.snapshot?.analysis?.event_time_ms }, ...reasons);
  const bothOrdered = [current,daily].every((c) => c.known && c.ema === c.vegas && ["up","down"].includes(c.ema));
  if (hard || !current.known || bothOrdered) {
    reading.scenarios.forEach((path,index) => { path.label=originalLabels[index]; });
    if (hard && situation.nextCheck?.text) reading.next=situation.nextCheck.text;
    return reading;
  }
  const flow = groups.flow || {};
  const participation = flow.state === "observed" && flow.relation === "divergent" ? "现货与合约参与分歧，先区分延续与反转"
    : flow.participation === "short_covering_candidate" ? "反弹伴随持仓收缩，回补与新增趋势待区分"
    : flow.participation === "long_exit_candidate" ? "下跌伴随持仓收缩，退出与企稳待区分" : null;
  const focus = chosen ? `${chosen.research.role === "reversal" ? current.vegas === chosen.research.direction ? "顺VEGAS的EMA修复" : "EMA反转" : chosen.research.role === "continuation" ? "EMA延续" : "结构研究"}路径出现${newObservation.length === 1 ? "结构复测条件" : chosen.research.state === "participation_observed" ? "主动成交参与，结构待核验" : "量价参与支持"}` : participation || group.priceContext.title;
  const headline = participation && newObservation.length !== 1 ? participation : focus;
  reading.title = `${current.title}；${headline}`;
  reading.regime = `primary_${current.state}`;
  const classic = groups.classic?.fourHour;
  const classicText = ["above","at_upper","inside","at_lower","below"].includes(classic?.state) ? classic.text : "";
  const otherConflict = (situation.conflicts || []).find((text) => text && text !== flow.conflict);
  reading.implication = [current.explanation,classicText,group.priceContext.text,
    chosen ? chosen.research.evidence.join("；") : [flow.text,flow.conflict,"两条路径按各自的结构与资金条件核验，当前尚不足以确认其中一条。"].filter(Boolean).join(" "),
    otherConflict].filter(Boolean).join(" ");
  const eventCheck = situation.nextCheck?.kind === "event" ? situation.nextCheck.text + " " : "";
  reading.next = eventCheck + (chosen ? chosen.next : reading.scenarios.map((p) => `${p.side === "long" ? "多头" : "空头"}：${p.next}`).join("；"));
  const marketText = [...new Set([reading.implication,...(situation.support || []),
    ...(situation.conflicts || []),...(situation.alternatives || []),"下一步：" + reading.next])].join(" ");
  if (reading.reasons.some((r) => r.id === "market_situation")) {
    reading.reasons = reading.reasons.map((r) => r.id === "market_situation" ? { ...r, text: marketText } : r);
  } else {
    reading.reasons.push({id:"market_situation",label:"当前情景与主要矛盾",text:marketText,
      refs:reading.inputIds,time:four?.snapshot?.analysis?.event_time_ms});
  }
  situation.title = reading.title;
  situation.explanation = reading.implication;
  situation.id = `${reading.regime}_${group.classification}`;
  situation.next = reading.next;
  situation.nextCheck = { kind: "structure_and_participation", text: reading.next };
  return reading;
}
