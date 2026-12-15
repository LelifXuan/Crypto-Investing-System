// One descriptive reading of published evidence. No network, execution, scoring,
// voting, risk-budget calculation, or replacement of canonical permissions.
import { directionLabel, number, priceView, researchProfile, systemsLabel, utc } from "./model.js";
import { calendarReading, ethStakingReading, ethWithdrawalReading, liquidityReading, macroReading, onchainReading, retestObservation, windowReading } from "./observations.js";
import { buildSituationInput } from "./situation_inputs.js";
import { classifySituation } from "./situations.js";
import { describeConditionChanges } from "./condition_transitions.js";
import { describeSituationTransition, SCENARIO_TRANSITION_VERSION } from "./situation_transitions.js";

export const REASONING_VERSION = "research-reading-v17";
const BULL = "bullish_alignment", BEAR = "bearish_alignment";
const directional = (value) => [BULL, BEAR].includes(value);
const ready = (view) => view?.status === "ready";
const currentProfile = (view) => !!researchProfile(view?.trend_systems)
  && view?.snapshot?.analysis?.formula_version === researchProfile(view.trend_systems).price
  && (view?.trend_systems?.formula_version === "ema-vegas-confirmation-v2"
    || (researchProfile(view?.trend_systems)?.arrangement
      && view.trend_systems.confirmation_basis === "period_complete_arrangement"
      && typeof view.trend_systems.history_contiguous === "boolean"
      && (view.snapshot.analysis.ema?.[researchProfile(view.trend_systems).periods[0]]?.value != null ? priceRelation(view) !== null : view.trend_systems[`price_vs_ema${researchProfile(view.trend_systems).periods[0]}`] === "unavailable")));
const ordered = (view) => currentProfile(view)
  && [view.trend_systems.ema_maturity, view.trend_systems.vegas_maturity].every((m)=>["ready","warming"].includes(m))
  && directional(view.trend_systems.combined_direction)
  && view.trend_systems.ema_direction === view.trend_systems.combined_direction
  && view.trend_systems.vegas_direction === view.trend_systems.combined_direction;
const confirmed = (view) => currentProfile(view) && view.trend_systems.confirmed === true
  && (!researchProfile(view.trend_systems)?.arrangement || view.trend_systems.history_contiguous === true)
  && view.trend_systems.ema_maturity === "ready" && view.trend_systems.vegas_maturity === "ready"
  && view.trend_systems.ema_direction === view.trend_systems.combined_direction
  && view.trend_systems.vegas_direction === view.trend_systems.combined_direction
  && directional(view.trend_systems.combined_direction);

// Exact decimal comparison only; formatted display may round, the conditions do
// not. Bounds reject unexpected exponents/huge inputs before BigInt allocation.
export function compareDecimal(left, right) {
  const parse = (value) => {
    if (typeof value !== "string" || value.length > 160) return null;
    const m = /^([+-]?)(\d+)(?:\.(\d+))?(?:[eE]([+-]?\d{1,3}))?$/.exec(value);
    if (!m) return null;
    const power = Number(m[4] || 0) - (m[3] || "").length;
    if (Math.abs(power) > 160) return null;
    return [BigInt((m[1] === "-" ? "-" : "") + m[2] + (m[3] || "")), power];
  };
  const a = parse(left), b = parse(right); if (!a || !b) return null;
  const scale = Math.min(a[1], b[1]);
  const x = a[0] * 10n ** BigInt(a[1] - scale), y = b[0] * 10n ** BigInt(b[1] - scale);
  return x === y ? 0 : x > y ? 1 : -1;
}

function structureLevel(analysis, role) {
  return analysis?.key_levels?.find((item) => item.role === role
    && ["closed_breach", "unbreached_anchor"].includes(item.state)
    && compareDecimal(item.price, "0") === 1 && Number.isSafeInteger(item.confirmed_at_ms)
    && Number.isSafeInteger(item.anchor_open_ms) && item.anchor_open_ms < item.confirmed_at_ms
    && item.confirmed_at_ms <= analysis.event_time_ms);
}
const levelText = (level) => level ? `${number(level.price, 8)} USDT` : "尚无已确认锚点";

function priceRelation(view) {
  const s=view?.trend_systems, a=view?.snapshot?.analysis;
  const profile = researchProfile(s);
  if (!profile?.arrangement) return null;
  const fast = profile.periods[0];
  const value=compareDecimal(a?.close,a?.ema?.[fast]?.value);
  const relation=({"1":"above","-1":"below","0":"at"})[String(value)];
  return relation && relation === s[`price_vs_ema${fast}`] ? relation : null;
}

function diagnosticReasons(day, four) {
  const positions=[], seeds=[], coverage=[];
  for (const [view,label] of [[day,"日线"],[four,"4H"]]) {
    const s=view?.trend_systems;
    const profile = researchProfile(s);
    if (!profile?.arrangement) continue;
    const periods = profile.periods, fast = periods[0];
    if ([s.ema_maturity,s.vegas_maturity].some((m)=>m !== "ready")) coverage.push(`${label}已发布 ${view.snapshot.analysis.closed_bars} 根闭合 K 线；EMA${periods.join("/")} 需至少 ${periods[2]} 根，完整 VEGAS 需至少 676 根`);
    const relation=priceRelation(view);
    if (relation) positions.push(`${label}价格 ${number(view.snapshot.analysis.close,8)} USDT 在 EMA${fast}（${number(view.snapshot.analysis.ema[fast].value,8)}）${({above:"上方",below:"下方",at:"同一价位"})[relation]}`);
    for (const [key,name] of [["ema","EMA"],["vegas","VEGAS"]]) {
      const d=s.seed_diagnostics?.[key];
      if (d?.status === "sensitive" && d.decision_use === "initial_value_diagnostic_only") seeds.push(`${label} ${name} 最大首价种子残余权重 ${d.max_weight}`);
    }
  }
  const refs=[day?.snapshot?.snapshot_id,four?.snapshot?.snapshot_id].filter(Boolean);
  return [
    ...(coverage.length ? [{id:"period_coverage",label:"周期数据完整性",text:`${coverage.join("；")}。不足周期不生成对应均线，不能用初值诊断或其他周期替代。`,refs,time:four?.snapshot?.analysis?.event_time_ms}] : []),
    ...(positions.length ? [{id:"price_position",label:"价格与排列分开核验",text:`${positions.join("；")}。价格位置不改写均线排列；交易时机仍看结构触发与失效。`,refs,time:four?.snapshot?.analysis?.event_time_ms}] : []),
    ...(seeds.length ? [{id:"seed_sensitivity",label:"初值敏感度",text:`${seeds.join("；")}。数值按首价种子计算；该权重仅作诊断，不是价格误差上界，也不是胜率，不作为额外排列门槛。周期不足仍保留缺口。`,refs,time:four?.snapshot?.analysis?.event_time_ms}] : []),
  ];
}

function matchedChart(state, view) {
  const chart = state.chart;
  return chart && view?.snapshot && chart.snapshot_id === view.snapshot.snapshot_id
    && chart.input_hash === view.snapshot.analysis.input_hash
    && ["asset", "product", "timeframe"].every((key) => chart.series?.[key] === view.series[key]) ? chart : null;
}

function scenario(side, view, analysis, blocked, day, state) {
  const long = side === "long", s = view?.trend_systems;
  const trigger = structureLevel(analysis, long ? "resistance" : "support");
  const invalidation = structureLevel(analysis, long ? "support" : "resistance");
  const broken = trigger?.state === "closed_breach";
  const filtered = currentProfile(view) && s?.vegas_direction === (long ? BEAR : BULL);
  let status = "waiting_structure", label = "等待结构确认";
  let next = trigger ? `${long ? "4H 收盘收复" : "4H 收盘失守"} ${levelText(trigger)}，再核验${long ? "回踩守住" : "反抽受阻"}` : "等待已确认的 4H 高低点，暂不生成触发价";
  if (broken) { status = "waiting_retest"; label = "收盘已越过，待复测"; next = `${levelText(trigger)} 已被收盘越过；${long ? "回踩能否守住" : "反抽能否受阻"}尚未自动确认`; }
  const proof = retestObservation(state,compareDecimal,side,trigger);
  if (proof?.status === "retest_latest") {
    status = "structure_observed"; label = "本根收盘出现复测条件";
    next = `${levelText(trigger)} 突破后，后续 K 线收盘${long ? "守住" : "受阻"}；核对计划与资金边界`;
  } else if (proof?.status === "retest_held") {
    status = "prior_retest"; label = "此前复测保持，非新触发";
    next = `${levelText(trigger)} 此前复测距今 ${proof.bars_since_retest} 根；当前未再次触发，不沿用旧触发追入`;
  } else if (proof?.status === "invalidated") {
    status = "structure_invalidated"; label = "本轮突破条件已失效";
    next = `${levelText(trigger)} 被后续收盘${long ? "重新失守" : "重新收复"}；本轮条件失效，等待新序列`;
  } else if (proof?.status === "waiting_break" && broken) {
    next = `${levelText(trigger)} 当前在收盘另一侧，但尚无锚点确认后的可核验突破序列`;
  }
  if (proof && !proof.current) { status="last_known_structure";label="上次结构核验，待更新";next=`上次核验：${next}；先更新本次窗口核验。`; }
  if (filtered) { status = "vegas_filtered"; label = long ? "4H VEGAS 不看多" : "4H VEGAS 不看空"; next = `先等 4H VEGAS ${long ? "空头" : "多头"}排列解除；触轨本身不解除过滤`; }
  if (blocked) { status = "evidence_blocked"; label = "证据待核验"; next = blocked; }
  const contrary = ordered(day) && day.trend_systems.combined_direction === (long ? BEAR : BULL);
  return { side, status, label, next, trigger, invalidation, structuralObservation:proof,
    invalidationText: invalidation ? `4H 收盘${long ? "失守" : "收复"} ${levelText(invalidation)}，重检该方向假设${invalidation.state === "closed_breach" ? "；该边界本版已被越过" : ""}` : "缺少相反侧结构锚点，失效价尚不能确定",
    relation: contrary ? "逆日线背景，属于反转研究" : "仅列研究条件，尚未形成执行许可" };
}

function auxiliary(state) {
  const rows = [], ids = [];
  const sources = state.coinglass?.asset === state.asset ? state.coinglass.sources || [] : [];
  const price = priceView(state, state.asset, "4h")?.snapshot?.analysis;
  // Auxiliary facts must be known by the workbench read, not a fabricated
  // historical decision at candle close. Old report dates remain visible.
  const cutoff = Date.parse(state.data?.generated_at);
  if (!Number.isFinite(cutoff)) return { rows, ids };
  for (const metric of ["funding", "liquidation", "etf", "oi"]) {
    const source = sources.find((item) => item.metric === metric), record = source?.record;
    const fact = record?.fact;
    const contract = {oi:["aggregate_oi_usd_4h","USD","provider_aggregate"],funding:["okx_funding_rate_4h","percentage_points","OKX_USDT_SWAP"],liquidation:["selected_venues_liquidation_usd_4h","USD","Binance,OKX,Bybit"],etf:["etf_net_flow_daily","USD","provider_etf_roster"]}[metric];
    if (!fact || fact.asset !== state.asset || !record.fact_id || !price || !Number.isFinite(cutoff)) continue;
    if (fact.source !== "coinglass" || fact.metric !== contract[0] || fact.unit !== contract[1] || fact.metadata?.scope !== contract[2]) continue;
    const known = Date.parse(fact.available_at), at = Date.parse(fact.event_time);
    if (!Number.isFinite(known) || !Number.isFinite(at) || known > cutoff || at > cutoff) continue;
    const current = ready(source) && !state.coinglassError && cutoff - at <= (metric === "etf" ? 4 * 86400000 : 8 * 3600000);
    const v = fact.values || {}, old = current ? "" : "上次证据：";
    let text = "", impact = "background";
    if (metric === "funding") {
      const sign = compareDecimal(v.close, "0");
      if (sign === 0) impact = "no_change";
      if (sign !== null) text = `${old}OKX USDT 永续费率 ${number(v.close, 8)}%：${sign > 0 ? "该费率方向下多头承担成本" : sign < 0 ? "该费率方向下空头承担成本" : "本次费率为零"}；${state.product === "SPOT" ? "仅作永续市场背景" : "不是个人合约已结算费用"}，单点不能判定拥挤`;
    } else if (metric === "liquidation") {
      const cmp = compareDecimal(v.aggregated_long_liquidation_usd, v.aggregated_short_liquidation_usd);
      const zero = compareDecimal(v.aggregated_long_liquidation_usd,"0") === 0 && compareDecimal(v.aggregated_short_liquidation_usd,"0") === 0;
      if (zero) impact = "no_change";
      if (cmp !== null) text = zero ? `${old}样本交易所报告清算金额为零；不代表整个市场没有清算` : `${old}样本交易所已发生清算${cmp > 0 ? "以多头为主" : cmp < 0 ? "以空头为主" : "多空金额相同"}；这是此前去杠杆，不能证明风险出清或下个方向`;
    } else if (metric === "etf") {
      const sign = compareDecimal(v.net_flow_usd, "0");
      if (sign !== null) { impact = sign < 0 ? "supply_caution" : sign === 0 ? "no_change" : "background"; text = `${old}供应商所列 ETF 报告净${sign > 0 ? "流入" : sign < 0 ? "流出" : "流量为零"} ${number(v.net_flow_usd, 2)} USD；报告日证据，不确认 4H 入场`; }
    } else if (compareDecimal(v.close, "0") !== null) text = `${old}OI ${number(v.close, 2)} USD 只有当前水平；缺少同口径前值，不能认定新增多头或空头`;
    if (text) { rows.push({ id:metric, text, current, impact:current ? impact : "historical", time:fact.event_time, factId:record.fact_id }); ids.push(record.fact_id); }
  }
  const evidence = state.evidence?.asset === state.asset ? state.evidence : null;
  for (const record of evidence?.records || []) {
    const fact = record.fact, v = fact?.values || {};
    if (fact?.asset !== state.asset || !record.fact_id || Date.parse(fact.available_at) > cutoff || !Number.isFinite(Date.parse(fact.available_at)) || !Number.isFinite(Date.parse(fact.event_time)) || Date.parse(fact.event_time) > cutoff) continue;
    let text = "";
    if (state.asset === "ETH" && fact.metric === "validator_queue_eth" && fact.source === "validatorqueue") text = "ETH 进入 / 退出队列是排队需求，不能把退出队列直接当作已提款或卖压；尚不足以改变 4H 方向";
    if (state.asset === "HYPE" && fact.metric === "assistance_buyback_gross" && fact.source === "hyperliquid" && compareDecimal(v.gross_quantity, "0") === 1) text = "HYPE 单笔回购不能推成全天买盘；缺少完整汇总，不用它抵消结构破坏";
    if (text && !rows.some((r) => r.id === "public")) { const current = ready(evidence) && !state.evidenceError && cutoff - Date.parse(fact.event_time) <= 36 * 3600000; rows.push({id:"public",text:(current ? "" : "上次证据：")+text,current,impact:current ? "background" : "historical",time:fact.event_time,factId:record.fact_id}); ids.push(record.fact_id); }
  }
  const schedule = evidence?.supply_schedule;
  if (state.asset === "HYPE" && schedule && Number.isFinite(cutoff) && Date.parse(schedule.observed_at) <= cutoff) {
    const next = schedule.nodes?.find((n) => n.scheduled_date >= new Date(cutoff).toISOString().slice(0,10));
    if (next) rows.push({id:"schedule",text:`HYPE 下一计划解锁 ${next.scheduled_date}，${number(next.quantity,0)} HYPE；只确认计划，尚无领取或可售证据，不单独产生做空判断`,current:true,impact:"calendar",time:schedule.observed_at});
  }
  return { rows, ids };
}

export function researchReading(state, options={}) {
  const day = priceView(state, state.asset, "1d"), four = priceView(state, state.asset, "4h");
  const d = day?.snapshot?.analysis, f = four?.snapshot?.analysis;
  const inputIds = [day?.snapshot?.snapshot_id, four?.snapshot?.snapshot_id].filter(Boolean);
  const missing = !d || !f, old = !missing && (!ready(day) || !ready(four) || state.priceReadError);
  const legacy = !missing && (!currentProfile(day) || !currentProfile(four) || day.trend_systems.formula_version !== four.trend_systems.formula_version);
  const cutoff = Date.parse(state.data?.generated_at);
  const clocks = !missing && (!Number.isFinite(cutoff) || [d,f].some((a) => !Number.isSafeInteger(a.event_time_ms) || a.event_time_ms > cutoff || !Number.isFinite(Date.parse(a.available_at)) || Date.parse(a.available_at) > cutoff));
  const gaps = !missing && [d, f].some((a) => a.quality !== "closed_candles" || a.gaps?.length);
  const mature = !missing && confirmed(day) && confirmed(four);
  const dt = day?.trend_systems?.combined_direction, ft = four?.trend_systems?.combined_direction;
  const support = structureLevel(f, "support"), resistance = structureLevel(f, "resistance");
  const liquidity=liquidityReading(state,compareDecimal,{support,resistance});
  const calendar=calendarReading(state);
  const onchain=onchainReading(state,compareDecimal);
  const withdrawals=ethWithdrawalReading(state);
  const staking=ethStakingReading(state,compareDecimal,withdrawals.hasEvidence);
  const macro=macroReading(state,compareDecimal);
  const challenged = ordered(day) && (dt === BULL ? support : resistance)?.state === "closed_breach";
  const blocked = missing ? "等待日线与 4H 完整价格证据" : old ? "旧证据待更新，暂不确认新条件" : clocks ? "证据时间无法核对，先刷新已发布版本" : legacy ? ([day,four].some((v)=>researchProfile(v?.trend_systems)?.arrangement) ? "排列投影口径或价格位置无法核对，先刷新已发布版本" : "旧参数待刷新为 EMA6/24/52 与 EMA12 判定口径") : gaps ? "行情输入有缺口，先核验连续性" : "";
  const long = scenario("long", four, f, blocked, day, state), short = scenario("short", four, f, blocked, day, state);
  let regime = "unresolved", title = [day,four].every((v)=>researchProfile(v?.trend_systems)?.arrangement) ? "双系统尚未同向，先核验 4H 结构" : "方向尚未收敛，先核验 4H 结构", tone = "neutral";
  let implication = "EMA 与 VEGAS 按一个趋势证据组处理；纠缠和缺失都不补成方向。";
  let next = "先等 4H EMA 与 VEGAS 排列一致，再核验收盘突破与复测。";
  if (missing) { regime = "missing"; title = "价格证据尚未齐备"; implication = "系统还不能完成日线背景与 4H 条件的联合核验。"; next = blocked; }
  else if (old) { regime = "last_known"; title = "当前保留上次研究证据"; implication = "以下只解释上次版本，不能把旧排列当作当前确认。"; next = blocked; }
  else if (legacy || gaps || clocks) { regime = "data_quality"; title = "先核验数据，暂不更新方向判断"; implication = blocked; next = blocked; }
  else if (challenged) { regime = "structure_challenge"; title = "原趋势受到结构挑战，先重检假设"; implication = `日线${dt === BULL ? "偏多" : "偏空"}，但 4H 已越过相反侧锚点；不能只凭长周期排列继续沿用原判断。`; next = dt === BULL ? short.next : long.next; }
  else if (mature && dt === ft) { regime = "aligned"; tone = dt === BULL ? "bullish" : "bearish"; title = `日线与 4H 同向${dt === BULL ? "偏多" : "偏空"}，顺势条件待完成`; implication = "两个周期的趋势证据一致；这缩小研究方向，但不证明当前价格适合追入。"; next = dt === BULL ? long.next : short.next; }
  else if (mature && dt !== ft) { regime = "countertrend"; title = dt === BULL ? "日线偏多，4H 偏空；先等短周期恢复" : "日线偏空，4H 偏多；当前是逆日线反弹"; implication = "长周期观点不能替代当前入场时机。顺势与反转应使用各自的触发和失效条件，不能在浮亏后互换理由。"; next = dt === BULL ? long.next : short.next; }
  else if (ordered(day) && ordered(four)) {
    regime = dt === ft ? "observed_aligned" : "observed_countertrend";
    title = dt === ft ? `日线与 4H 排列同向${dt === BULL ? "偏多" : "偏空"}，仍在预热` : `日线排列${dt === BULL ? "偏多" : "偏空"}，4H 排列${ft === BULL ? "偏多" : "偏空"}；时机有分歧`;
    implication = "现有均线顺序可观察，部分起始值影响仍在衰减；排列未充分收敛，也不等于当前入场时机成立。";
    next = dt === BULL ? long.next : short.next;
  }
  else if ([day, four].some((v) => [v?.trend_systems?.ema_maturity, v?.trend_systems?.vegas_maturity].some((m) => ["immature", "missing", "warming"].includes(m)))) {
    const current=[day,four].some((v)=>researchProfile(v?.trend_systems)?.arrangement);
    regime = "immature"; title = current ? "部分均线周期不足，先核验已确认结构" : "趋势证据尚未成熟，先看已确认结构"; implication = current ? "不足所需周期的均线不生成值；周期完整、排列和初值诊断分别展示。" : "排列仍可观察；缺失慢轨或仍在预热时，不把双系统趋势写成已经确认。"; next = `4H 支撑 ${levelText(support)} / 阻力 ${levelText(resistance)}；先核验收盘反应，等待历史补齐。`;
  }
  else if (confirmed(day) && !confirmed(four)) {
    regime = "timing_unconfirmed"; title = dt === BULL ? "日线偏多，4H 尚未恢复同向" : "日线偏空，4H 尚未恢复同向";
    implication = "长周期背景仍在，当前 4H 入场时机没有随之成立；先解决短周期分歧。";
    next = dt === BULL ? long.next : short.next;
  }
  if (regime === "aligned" && (dt === BULL ? long : short).status === "structure_observed") {
    regime="aligned_structure";
    title=`日线与 4H 同向${dt === BULL ? "偏多" : "偏空"}，本根出现结构复测条件`;
    implication="趋势背景与闭合结构条件已对上；接下来核对资金、损失上限与期限。该条件不能追认为已经成交。";
  }
  const relation=priceRelation(four), pullback=(ft === BULL && relation === "below") || (ft === BEAR && relation === "above");
  if (["aligned","aligned_structure"].includes(regime) && pullback) {
    const structure=regime === "aligned_structure";
    regime=structure ? "aligned_structure_pullback" : "aligned_pullback";
    title=`日线与 4H ${ft === BULL ? "多头" : "空头"}排列，4H 价格${ft === BULL ? "回落" : "反弹"} EMA${researchProfile(four.trend_systems).periods[0]} ${ft === BULL ? "下方" : "上方"}${structure ? "；本根出现结构复测条件" : ""}`;
    implication=`排列与价格位置分别记录；${structure ? "闭合结构条件已出现，仍须核对计划与资金边界" : "回落或反弹本身不等于均线纠缠，继续核验结构触发与失效"}。当前不生成交易指令。`;
  }
  const chart = matchedChart(state, four), contact = chart?.technical?.vegas_observation;
  const contacts = contact?.timeframe === "4h" && contact.event_time_ms === f?.event_time_ms && contact.status !== "legacy_profile" ? contact.contacts || [] : [];
  const aux = auxiliary(state);
  const window = windowReading(state,compareDecimal);
  const currentAux = aux.rows.filter((item)=>item.current && item.impact !== "no_change");
  const material = currentAux.find((item)=>item.id === "etf") || currentAux.find((item)=>item.id === "schedule") || currentAux.find((item)=>item.id === "liquidation") || currentAux[0];
  const fundingBase = window.summary || material?.text || (aux.rows.length && !aux.rows.some((item)=>item.current) ? "资金来源保留上次证据，当前时点待核验；不改变本次趋势与结构判断。" : "资金证据暂不足以交叉核验主线；缺失或单次零值不补成看多或看空。");
  const fundingTakeaway=[fundingBase,onchain.summary,withdrawals.summary || staking.summary].filter(Boolean).join(" ");
  const structureText = [long,short].map((s)=>`${s.side === "long" ? "多头" : "空头"}路径：${s.label}。${s.next}`).join("；");
  const reasons = [
    { id:"trend", label:"趋势背景", text:missing ? blocked : `日线 ${systemsLabel(day)}；4H ${systemsLabel(four)}`, refs:inputIds, time:f?.event_time_ms },
    { id:"structure", label:"结构与时机", text:f ? `4H 支撑 ${levelText(support)}；阻力 ${levelText(resistance)}。${structureText}` : "等待结构证据", refs:four?.snapshot ? [four.snapshot.snapshot_id] : [], time:f?.event_time_ms },
  ];
  reasons.push(...diagnosticReasons(day,four));
  reasons.push(...window.rows);
  reasons.push(...liquidity.rows);
  reasons.push(...calendar.rows);
  reasons.push(...onchain.rows);
  reasons.push(...staking.rows);
  reasons.push(...withdrawals.rows);
  reasons.push(...macro.rows);
  for (const s of [long,short]) {
    const proof=s.structuralObservation;
    if (proof?.retest_close_ms || proof?.invalidated_close_ms) reasons.push({id:`retest_${s.side}`,label:`${s.side === "long" ? "多头" : "空头"}复测记录`,text:`${proof.current ? "" : "上次核验："}锚点确认 ${utc(proof.anchor.confirmed_at_ms)}；突破收盘 ${utc(proof.breakout_close_ms)}；复测收盘 ${utc(proof.retest_close_ms)}${proof.invalidated_close_ms ? `；失效收盘 ${utc(proof.invalidated_close_ms)}` : ""}。以上均为 UTC；OHLC 不还原盘中成交顺序。`,refs:[four.snapshot.snapshot_id],time:f.event_time_ms});
  }
  if (contacts.length) reasons.push({id:"contact",label:"反转候选",text:`本根 4H 有${[...new Set(contacts.map((c) => c.channel === "fast" ? "快轨" : "慢轨"))].join(" / ")}触及参考；只说明潜在停滞或反转，不能解除 VEGAS 方向过滤或认定反转成立。`,refs:[four.snapshot.snapshot_id],time:f.event_time_ms});
  const fib = chart?.technical?.fibonacci;
  if (fib) reasons.push({id:"fibonacci",label:"价位参考",text:fib.status === "ready" ? `已确认摆动提供回撤${fib.extension_status === "ready" ? "与拓展" : ""}价位，需结合上方结构触发；价位本身不是入场理由。` : "当前斐波那契结构已失效或锚点不足，不使用其旧价位确认机会。",refs:[four.snapshot.snapshot_id],time:f.event_time_ms});
  for (const item of aux.rows) if (!window.rows.some((r)=>r.id === `window_${item.id}`)) reasons.push({id:`aux_${item.id}`,label:({funding:"持仓成本",liquidation:"去杠杆观测",etf:"日度需求",oi:"增仓证据",public:"供需边界",schedule:"供给日历"})[item.id],text:item.text,refs:item.factId ? [item.factId] : [],time:item.time});
  const reading = { version:REASONING_VERSION, asset:state.asset, product:state.product, regime, title, implication, next, tone,
    availability:missing ? "missing" : old ? "last_known" : clocks || gaps || legacy ? "unverified" : "published", scenarios:[long,short], reasons, auxiliary:aux.rows, fundingTakeaway, fundingTakeawayTime:window.summary ? window.time : material?.time, windowStatus:window.status, windowRecords:window.records, windowSources:window.sources || [], windowSpan:window.span,
    liquidityTakeaway:liquidity.summary,
    macroTakeaway:[calendar.summary,macro.summary].filter(Boolean).join(" "),
    macroContextTakeaway:macro.summary,
    onchainTakeaway:onchain.summary,
    ethStakingTakeaway:staking.summary,
    ethWithdrawalTakeaway:withdrawals.summary,
    inputIds:[...new Set([...inputIds,...aux.ids,...window.records.map((r)=>r.fact_id),...liquidity.records.map((r)=>r.fact_id),...calendar.ids,...onchain.ids,...macro.ids,...staking.ids,...withdrawals.ids])],
    boundary:"入场、资金上限、最大损失与到期退出仍须写入个人计划。当前不输出买卖指令或胜率。",
    evidenceClock:f && d ? `分析截止 ${utc(cutoff)} UTC；4H 收盘 ${utc(f.event_time_ms)} UTC；日线收盘 ${utc(d.event_time_ms)} UTC` : "等待已发布收盘证据" };
  const conditionChanges=describeConditionChanges({asset:state.asset,product:state.product,asOf:state.data?.generated_at,
    four,daily:day,observations:state.observations,availability:reading.availability,readError:state.observationsError},compareDecimal);
  reading.conditionChanges=conditionChanges;
  reading.inputIds=[...new Set([...reading.inputIds,...conditionChanges.references])];
  const input=buildSituationInput(state, reading, compareDecimal,{calendar,liquidity,onchain,staking,withdrawals,macro,contacts,fib});
  const volatility=conditionChanges.currentHistory?.volatility;
  if (["expanding","contracting","unchanged"].includes(volatility?.change)) input.volatility={availability:"current",
    comparison:"adjacent_closed",change:({expanding:1,contracting:-1,unchanged:0})[volatility.change],levelObserved:true};
  const baseline=options.volatilityBaseline;
  if (baseline?.basis === "truncated_current_history" && baseline.source_snapshot_id === four?.snapshot?.snapshot_id
    && baseline.series?.asset === state.asset && baseline.series?.product === state.product && baseline.series?.timeframe === "4h"
    && baseline.price_formula_version === f?.formula_version
    && baseline.source_input_hash === f?.input_hash && baseline.event_time_ms === f?.event_time_ms-14400000
    && Date.parse(baseline.source_published_at) <= cutoff && Date.parse(baseline.source_available_at) <= cutoff
    && [0,1].includes(compareDecimal(baseline.natr_14,"0")) && [0,1].includes(compareDecimal(f.natr_14,"0"))) {
    input.volatility={availability:"current",comparison:"adjacent_closed",change:compareDecimal(f.natr_14,baseline.natr_14),levelObserved:true};
  }
  const situation = classifySituation(input);
  reading.situation = situation;
  reading.classicTakeaway=situation.groups.classic.summary;
  if (reading.classicTakeaway) reading.reasons.push({id:"classic",label:"经典形态与观察边界",
    text:reading.classicTakeaway+" 拟合边界和已确认摆动锚点分开核验，不作为独立方向票；形态滚动重选不自动记为市场变化。",
    refs:input.classic?.references || [],time:cutoff});
  reading.momentumTakeaway=situation.groups.momentum.summary;
  reading.indicatorContextTakeaway=situation.groups.indicatorContext.summary;
  if(reading.indicatorContextTakeaway) reading.reasons.push({id:"indicator_context",label:"趋势强度与量价参考",
    text:reading.indicatorContextTakeaway+" ADX只分强度，DI侧别与排列分开；VWAP为滚动典型价加权，不是持仓成本；OBV不代表主动买卖。KDJ/CCI只作同源动量参考，不重复增加确认。",
    refs:input.indicatorContext?.references || [],time:cutoff});
  if (reading.momentumTakeaway) reading.reasons.push({id:"momentum",label:"动量与收盘价波动",
    text:reading.momentumTakeaway+" RSI分区沿用30/45/60/75；MACD采用12/26/9、柱值不乘二；BOLL采用20根总体方差、两倍标准差。均由同份价格派生，不增加独立确认或解除原结构边界。",
    refs:input.momentum?.references || [],time:cutoff});
  if (situation.availability === "current" && situation.id !== "unresolved"
    && !["immature", "observed_aligned", "observed_countertrend"].includes(regime)) {
    reading.title = situation.title;
    if (["structure_conflict", "setup_invalidated", "trend_structure_challenged"].includes(situation.id)) reading.tone = "neutral";
    const hardStructure=["structure_conflict","setup_invalidated","trend_structure_challenged"].includes(situation.id);
    reading.implication = [situation.explanation,!hardStructure && !["unknown","no_model","ended"].includes(situation.groups.classic.fourHour.state) ? situation.groups.classic.fourHour.text : "", situation.conflicts[0]
      || (!hardStructure ? situation.alternatives[0] : "")].filter(Boolean).join(" ");
    reading.reasons.unshift({id:"market_situation", label:"当前情景与主要矛盾",
      text:[situation.explanation, ...situation.support, ...situation.conflicts, ...situation.alternatives,
        `下一步：${situation.next}`].join(" "), refs:reading.inputIds, time:cutoff});
  }
  if (situation.availability === "current" && (situation.nextCheck.kind !== "structure" || ["above","at_upper","inside","at_lower","below"].includes(situation.groups.classic.fourHour.state)
    || ["structure_conflict","setup_invalidated","trend_structure_challenged"].includes(situation.id))) reading.next=`${situation.nextCheck.text} 原条件：${reading.next}`;
  if (conditionChanges.status !== "unavailable") {
    const known=conditionChanges.knownInputs;
    const knowledge=known?.status !== "unavailable" ? `按当前规则重建收盘前已知价格条件：${known.text}`
      : "未取得完整的收盘前已知发布，暂不比较当时条件。";
    reading.reasons.push({id:"condition_change",label:"相邻收盘的价格条件变化",
      text:`按当前已知历史回算：${conditionChanges.text}${conditionChanges.status === "four_hour_only" ? " 前序日线不足，仅比较4H。" : ""} ${knowledge} 这里只比较价格条件，未重建当时的资金与事件背景，也不代表过去保存的判断。`,
      refs:conditionChanges.references,time:cutoff});
  }
  const scenarioChanges=options.withoutHistory ? {version:SCENARIO_TRANSITION_VERSION,scope:"same_rules_known_inputs_not_saved_decision",
    status:"unavailable",reason:"internal_comparison",change:"unknown",summary:"",changes:[],references:[]}
    : describeSituationTransition(state,reading,researchReading);
  reading.scenarioChanges=scenarioChanges;
  reading.inputIds=[...new Set([...reading.inputIds,...scenarioChanges.references])];
  if (scenarioChanges.status !== "unavailable") {
    reading.reasons=reading.reasons.filter((r)=>r.id !== "condition_change");
    reading.reasons.push({id:"scenario_change",label:"整段情景与主要矛盾的变化",
      text:`此前：${scenarioChanges.previous.title}；当前：${scenarioChanges.current.title}。${scenarioChanges.summary} ${scenarioChanges.changes.filter((c)=>!scenarioChanges.summary.includes(c.text)).map((c)=>c.text).join(" ")} 采用同一套当前规则重建收盘前已知输入，不是过去保存的判断；技术参考固定为规范自动4H，不还原未保存的手动设置。`,
      refs:scenarioChanges.references,time:cutoff});
  }
  return reading;
}
