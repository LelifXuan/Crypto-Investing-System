// Adjacent closed PRICE conditions only. Historical background/participation
// must be reconstructed separately before claiming a whole-scenario transition.
// No fetching, state, timers, DOM, permission or indicator vote counts.
import { researchProfile } from "./model.js";
import { classifySituation } from "./situations.js";

export const CONDITION_TRANSITION_VERSION = "closed-price-transition-v1";
const FOUR = 14400000, DAY = 86400000;
const SIDES = ["long", "short"];
const ACTIVE = ["waiting_retest", "retest_latest", "retest_held"];
const STATUSES = ["waiting_break", ...ACTIVE, "invalidated"];
const marketKeys = ["provider", "asset", "quote", "product", "bar_timezone"];
const stamp = (n) => Number.isSafeInteger(n) && n >= 0;
const clock = (s) => typeof s === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(s) ? Date.parse(s) : NaN;
const sameMarket = (a,b) => marketKeys.every((k)=>a?.[k] != null && a[k] === b?.[k]);
const missing = (reason) => ({status:"unavailable", reason, change:"unknown"});
const label = (side) => side === "long" ? "多头" : "空头";
const direction = (f) => {
  const s=f.trend_systems;
  if ([s.ema_maturity,s.vegas_maturity].some((m)=>m !== "ready")) return "unknown";
  if (s.combined_direction === "mixed" || s.combined_direction === "conflict") return "mixed";
  return s.confirmed === true && s.ema_direction === s.combined_direction && s.vegas_direction === s.combined_direction
    ? ({bullish_alignment:"up",bearish_alignment:"down"})[s.combined_direction] || "unknown" : "unknown";
};

function validFrame(f, timeframe, cutoff, compare) {
  const s=f?.trend_systems, duration=timeframe === "4h" ? FOUR : DAY;
  const profile = researchProfile(s);
  return profile?.arrangement === true && typeof compare === "function" && f?.series?.timeframe === timeframe
    && f.series.provider === "okx" && f.series.quote === "USDT" && f.series.bar_timezone === "UTC"
    && ["BTC","ETH","HYPE","OKB"].includes(f.series.asset) && ["SPOT","SWAP"].includes(f.series.product)
    && f.price_formula_version === profile.price && stamp(f.event_time_ms) && f.event_time_ms % duration === 0
    && Number.isFinite(cutoff) && f.event_time_ms <= cutoff
    && /^research-price:[0-9a-f]{64}$/.test(f.source_snapshot_id) && /^[0-9a-f]{64}$/.test(f.input_hash)
    && /^[0-9a-f]{64}$/.test(f.source_input_hash)
    && (f.basis !== "published_input" || f.input_hash === f.source_input_hash)
    && clock(f.source_available_at) >= f.event_time_ms
    && clock(f.source_published_at) >= clock(f.source_available_at) && clock(f.source_published_at) <= cutoff
    && Number.isInteger(f.closed_bars) && f.closed_bars >= 1 && f.closed_bars <= 5000
    && compare(f.close,"0") === 1
    && s.confirmation_basis === "period_complete_arrangement"
    && s.history_contiguous === true && JSON.stringify(s.ema_periods) === JSON.stringify(profile.periods) && s.vegas_reference_period === 12
    && [s.ema_maturity,s.vegas_maturity].every((m)=>["ready","immature","missing"].includes(m))
    && (s.ema_maturity !== "ready" || f.closed_bars >= profile.periods[2]) && (s.vegas_maturity !== "ready" || f.closed_bars >= 676)
    && Array.isArray(f.key_levels) && f.key_levels.length <= 2 && f.key_levels.every((x)=>x != null)
    && new Set(f.key_levels.map((x)=>x.role)).size === f.key_levels.length
    && Array.isArray(f.retests) && (timeframe === "1d"
      || f.retests.length === 2 && f.retests.every((r,i)=>r?.side === SIDES[i]));
}

function levelValid(l,f,compare) {
  return l && ["support","resistance"].includes(l.role) && l.formula === "unique_fractal_2_2"
    && ["closed_breach","unbreached_anchor"].includes(l.state) && compare(l.price,"0") === 1
    && stamp(l.anchor_open_ms) && stamp(l.confirmed_at_ms) && l.anchor_open_ms < l.confirmed_at_ms
    && l.confirmed_at_ms <= f.event_time_ms;
}

function sameAnchor(a,b,compare) {
  return !!a && !!b && ["role","formula","anchor_open_ms","confirmed_at_ms"].every((k)=>a[k] === b[k])
    && compare(a.price,b.price) === 0;
}

function proof(f,side,compare) {
  const r=f.retests.find((x)=>x.side === side), role=side === "long" ? "resistance" : "support";
  const l=f.key_levels.find((x)=>x.role === role);
  if (!r || !levelValid(l,f,compare) || !sameAnchor(l,r.anchor,compare)
    || r.formula_version !== "confirmed-anchor-close-retest-v1" || !STATUSES.includes(r.status)) return null;
  const beyond=compare(f.close,l.price) === (side === "long" ? 1 : -1);
  if ((l.state === "closed_breach") !== beyond) return null;
  const marks=[r.breakout_close_ms,r.retest_close_ms,r.invalidated_close_ms].filter((v)=>v != null);
  if (marks.some((v)=>!stamp(v) || v % FOUR || v < l.confirmed_at_ms || v > f.event_time_ms)) return null;
  if (r.status === "waiting_break") return marks.length === 0 ? r : null;
  if (!stamp(r.breakout_close_ms)) return null;
  if (ACTIVE.includes(r.status) && (!beyond && compare(f.close,l.price) !== 0 || r.invalidated_close_ms != null)) return null;
  if (r.retest_close_ms != null && r.retest_close_ms <= r.breakout_close_ms) return null;
  if (["retest_latest","retest_held"].includes(r.status) && (!stamp(r.retest_close_ms)
    || r.bars_since_retest !== (f.event_time_ms-r.retest_close_ms)/FOUR
    || (r.status === "retest_latest") !== (r.bars_since_retest === 0))) return null;
  if (r.status === "waiting_retest" && (r.retest_close_ms != null || r.bars_since_retest != null)) return null;
  if (r.status === "invalidated" && (!stamp(r.invalidated_close_ms) || r.invalidated_close_ms <= r.breakout_close_ms
    || r.retest_close_ms != null && r.retest_close_ms >= r.invalidated_close_ms || beyond)) return null;
  return r;
}

function structuralChange(before,after,side,compare) {
  const p=proof(before,side,compare), c=proof(after,side,compare);
  if (!p || !c) return {...missing("structure_unverified"),side};
  if (!sameAnchor(p.anchor,c.anchor,compare)) return {status:"not_comparable",side,change:"anchor_changed",text:`${label(side)}确认锚点已更换，重新核验结构，不能沿用原阶段。`};
  const sameEpisode=p.breakout_close_ms === c.breakout_close_ms;
  const result=(change,text)=>({status:"comparable",side,change,text,anchor:c.anchor,
    previous:p.status,current:c.status,breakout_close_ms:c.breakout_close_ms});
  if (c.status === "invalidated" && ACTIVE.includes(p.status) && sameEpisode && c.invalidated_close_ms === after.event_time_ms)
    return result("invalidated",`${label(side)}同一结构在本根收盘失效，原条件不能由其他背景恢复。`);
  if (c.status === "waiting_retest" && ["waiting_break","invalidated"].includes(p.status)
    && c.breakout_close_ms === after.event_time_ms)
    return result("emerged",`${label(side)}本根收盘越过同一确认边界，进入等待复测阶段。`);
  if (c.status === "retest_latest" && p.status === "waiting_retest" && sameEpisode && c.retest_close_ms === after.event_time_ms)
    return result("advanced",`${label(side)}由等待复测推进到本根复测；这不等于胜率提高或自动允许入场。`);
  if (c.status === "retest_latest" && ["retest_latest","retest_held"].includes(p.status)
    && sameEpisode && c.retest_close_ms === after.event_time_ms)
    return result("retested",`${label(side)}同一边界在本根再次复测；次数增加不等于更强确认。`);
  if (c.status === "retest_held" && ["retest_latest","retest_held"].includes(p.status)
    && sameEpisode && c.retest_close_ms === p.retest_close_ms)
    return result("continued",`${label(side)}此前复测仍保持，本根没有新的复测事件。`);
  if (p.status === c.status && sameEpisode && p.retest_close_ms === c.retest_close_ms && p.invalidated_close_ms === c.invalidated_close_ms)
    return result("continued",`${label(side)}同一结构阶段延续。`);
  return {...missing("episode_not_continuous"),side};
}

function trendChange(before,after) {
  const p=before.trend_systems,c=after.trend_systems, previous=direction(before),current=direction(after);
  if (p.ema_maturity !== c.ema_maturity || p.vegas_maturity !== c.vegas_maturity)
    return {change:"coverage_changed",previous,current,text:"均线周期覆盖发生变化，不能把刚补足的数据当作新趋势出现。"};
  if ([previous,current].includes("unknown")) return {change:"unknown",previous,current};
  return {change:previous === current ? "continued" : [previous,current].includes("mixed") ? "alignment_changed" : "direction_changed",previous,current};
}

const fastPeriod = (f) => researchProfile(f.trend_systems).periods[0];
const fastEMA = (f) => f[`ema_${fastPeriod(f)}`];

function priceInput(f,d,compare) {
  const structure={availability:"current",long:"unknown",short:"unknown",eventTimes:{},challenge:false};
  const phases={waiting_break:"unbroken",waiting_retest:"breakout",retest_latest:"retest",retest_held:"held",invalidated:"invalidated"};
  for (const side of SIDES) {
    const r=proof(f,side,compare); if (!r) continue;
    structure[side]=phases[r.status];
    structure.eventTimes[side]=r.status === "invalidated" ? r.invalidated_close_ms
      : ["retest_latest","retest_held"].includes(r.status) ? r.retest_close_ms : r.breakout_close_ms;
  }
  const day=d ? direction(d) : "unknown";
  const opposite=f.key_levels.find((l)=>l.role === (day === "up" ? "support" : "resistance"));
  structure.challenge=["up","down"].includes(day) && levelValid(opposite,f,compare) && opposite.state === "closed_breach";
  const volume=compare(f.quote_volume_ratio_20,"0"), position=compare(f.close,fastEMA(f));
  return {availability:"current",trend:{availability:"current",daily:day,fourHour:direction(f)},structure,
    activity:[0,1].includes(volume) ? {availability:"current",ratioToPrior20:compare(f.quote_volume_ratio_20,"1")} : null,
    position:position != null ? {availability:"current",fastPeriod:fastPeriod(f),relativeToFastEMA:position} : null};
}

// All frames must already have been canonical-verified by the observations API.
// This guard also prevents stale UI replies or saved inputs of another market
// from being compared. No inference from parent_snapshot_id or publication order.
export function comparePriceConditions(previous,current,compare,{asOf,basis="current_history",inputRelation}={}) {
  if (!["current_history","known_published_inputs"].includes(basis)) return missing("basis_invalid");
  if (basis === "known_published_inputs" && !["same_input","equivalent_values","window_changed","overlap_revised"].includes(inputRelation)) return missing("historical_input_relation_required");
  const p=previous?.four_hour,c=current?.four_hour,cutoff=clock(asOf);
  const priorCutoff=basis === "known_published_inputs" ? c?.event_time_ms-1 : cutoff;
  if (!validFrame(p,"4h",priorCutoff,compare) || !validFrame(c,"4h",cutoff,compare)
    || p.price_formula_version !== c.price_formula_version || !sameMarket(p.series,c.series) || c.event_time_ms-p.event_time_ms !== FOUR
    || p.basis !== (basis === "current_history" ? "truncated_current_history" : "published_input")
    || c.basis !== "published_input") return missing("adjacent_price_inputs_required");
  if (basis === "current_history" && (p.source_snapshot_id !== c.source_snapshot_id || p.source_input_hash !== c.source_input_hash)) return missing("current_history_origin_mismatch");
  const dailyValid=(d,f,at,expectedBasis)=>validFrame(d,"1d",at,compare) && d.price_formula_version === f.price_formula_version && sameMarket(d.series,f.series)
    && d.event_time_ms === Math.floor(f.event_time_ms/DAY)*DAY && d.basis === expectedBasis;
  const pd=dailyValid(previous.daily,p,priorCutoff,p.basis) ? previous.daily : null;
  const cd=dailyValid(current.daily,c,cutoff,c.basis) ? current.daily : null;
  const dailyComparable=!!pd && !!cd && (basis !== "current_history"
    || pd.source_snapshot_id === cd.source_snapshot_id && pd.source_input_hash === cd.source_input_hash);
  const sides=SIDES.map((side)=>structuralChange(p,c,side,compare));
  const fourTrend=trendChange(p,c),dailyTrend=dailyComparable ? trendChange(pd,cd) : {change:"unknown"};
  const natrBefore=compare(p.natr_14,"0"),natrAfter=compare(c.natr_14,"0");
  const natr=[natrBefore,natrAfter].every((x)=>[0,1].includes(x)) ? compare(c.natr_14,p.natr_14) : null;
  const beforeInput=priceInput(p,dailyComparable ? pd : null,compare),afterInput=priceInput(c,dailyComparable ? cd : null,compare);
  const beforeSituation=classifySituation(beforeInput),afterSituation=classifySituation(afterInput);
  let change="continued",text="相邻收盘的可比结构阶段与排列延续。";
  const event=sides.find((r)=>r.change === "invalidated") || sides.find((r)=>r.change === "advanced") || sides.find((r)=>r.change === "emerged") || sides.find((r)=>r.change === "retested");
  if (afterSituation.id === "structure_conflict") {change="unknown";text="当前相反结构的时序存在冲突，不能选择其中一个阶段作为情景推进。";}
  else if (event) {change=event.change;text=event.text;}
  else if (afterInput.structure.challenge && !beforeInput.structure.challenge && dailyComparable
    && sides.every((r)=>r.status === "comparable") && fourTrend.change !== "coverage_changed" && dailyTrend.change !== "coverage_changed") {
    change="challenged";text="本根价格结构与原日线背景发生新的冲突，需要重检原假设，尚不等于趋势已经反转。";
  } else if (sides.some((r)=>r.change === "anchor_changed")) {change="anchor_changed";text="已确认结构锚点发生更换，不能将新旧价位的阶段差直接解释为行情推进。";}
  else if ([fourTrend,dailyTrend].some((r)=>r.change === "coverage_changed")) {change="coverage_changed";text="数据周期覆盖发生变化，保留当前排列，但不声称本根新出现趋势。";}
  else if ([fourTrend,dailyTrend].some((r)=>["direction_changed","alignment_changed"].includes(r.change))) {change="alignment_changed";text="相邻闭合窗口的排列发生变化，结构触发与失效仍需单独核验。";}
  else if (sides.some((r)=>r.status === "unavailable") || fourTrend.change === "unknown") {change="unknown";text="部分前序价格条件不能连续比较，不判断整体延续或转换。";}
  const dayInputChanged=basis === "known_published_inputs" && dailyComparable
    && pd.event_time_ms === cd.event_time_ms && pd.input_hash !== cd.input_hash;
  // A change in what was known may include corrections and rolling seeds.
  // Keep the component observations, but never attribute all of it to one bar.
  if (basis === "known_published_inputs" && (inputRelation === "overlap_revised" || dayInputChanged)) {
    change="inputs_revised";text="前序已知输入与当前历史存在修订或同根日线输入变化，不能把全部差异归因于本根行情。";
  } else if (basis === "known_published_inputs" && inputRelation === "window_changed") {
    change="input_window_changed";text="前序与当前使用的历史窗口不同，排列差异可能受计算起点影响；本根变化应另看同一历史回算。";
  }
  const positionBefore=compare(p.close,fastEMA(p)),positionAfter=compare(c.close,fastEMA(c));
  const activityState=(f)=>[0,1].includes(compare(f.quote_volume_ratio_20,"0")) ? compare(f.quote_volume_ratio_20,"1") : null;
  const activityBefore=activityState(p),activityAfter=activityState(c);
  const relativeChange=(before,after)=>before == null || after == null ? "unknown" : before === after ? "continued" : "classification_changed";
  if (change === "continued" && natr != null && natr !== 0) text+=`同口径NATR较前根${natr>0 ? "上升" : "下降"}；这不提供多空方向。`;
  return {version:CONDITION_TRANSITION_VERSION,status:dailyComparable ? "comparable" : "four_hour_only",basis,
    scope:"closed_price_conditions_only",change,text,from_close_ms:p.event_time_ms,to_close_ms:c.event_time_ms,
    condition_key:JSON.stringify([CONDITION_TRANSITION_VERSION,basis,marketKeys.map((k)=>c.series[k]),p.event_time_ms,c.event_time_ms,p.input_hash,c.input_hash,pd?.input_hash || null,cd?.input_hash || null,inputRelation || null]),
    structure:sides,trend:{four_hour:fourTrend,daily:dailyTrend},
    position:{change:relativeChange(positionBefore,positionAfter),before:positionBefore,after:positionAfter,scope:`close_relative_to_own_ema${fastPeriod(c)}`},
    activity:{change:relativeChange(activityBefore,activityAfter),before:activityBefore,after:activityAfter,scope:"each_bar_relative_to_its_own_prior20_mean_not_raw_volume_growth"},
    volatility:{change:natr == null ? "unknown" : natr>0 ? "expanding" : natr<0 ? "contracting" : "unchanged",before:p.natr_14,after:c.natr_14},
    previous:beforeSituation,current:afterSituation,
    interpretation:basis === "current_history" ? "same_current_knowledge_recalculation" : "current_rules_on_preclose_known_inputs_not_saved_decision"};
}

function publishedFrame(view,retests=[]) {
  const s=view?.snapshot,a=s?.analysis;
  const profile = researchProfile(view?.trend_systems);
  if (!s || !a || !profile || view.status !== "ready") return null;
  const fast = profile.periods[0];
  return {basis:"published_input",source_snapshot_id:s.snapshot_id,source_input_hash:a.input_hash,
    source_published_at:s.published_at,source_available_at:a.available_at,series:a.series,
    event_time_ms:a.event_time_ms,input_hash:a.input_hash,price_formula_version:a.formula_version,
    closed_bars:a.closed_bars,close:a.close,[`ema_${fast}`]:a.ema?.[fast]?.value ?? null,
    atr_14:a.atr_14,natr_14:a.natr_14,quote_volume_ratio_20:a.quote_volume_ratio_20,
    trend_systems:view.trend_systems,key_levels:a.key_levels,retests};
}

// Bind canonical publications and knowledge time, independently of chart slicing.
export function describeConditionChanges({asset,product,asOf,four,daily,observations,availability,readError},compare) {
  const empty=(reason)=>({version:CONDITION_TRANSITION_VERSION,scope:"closed_price_conditions_only",
    status:"unavailable",reason,text:"",currentHistory:null,knownInputs:null,references:[]});
  const c=observations?.condition_context,f=four?.snapshot,d=daily?.snapshot;
  if (availability !== "published" || readError || !c) return empty("condition_context_unavailable");
  if (c.formula_version !== "closed-condition-context-v1" || !["ready","four_hour_only","daily_archive_unavailable"].includes(c.status)
    || c.snapshot_id !== f?.snapshot_id || c.input_hash !== f?.analysis?.input_hash
    || c.day_snapshot_id !== (d?.snapshot_id || null) || clock(c.as_of) !== clock(asOf)
    || observations.snapshot_id !== c.snapshot_id || observations.input_hash !== c.input_hash
    || clock(observations.as_of) !== clock(asOf) || observations.price?.status !== "paired"
    || c.to_close_ms !== f?.analysis?.event_time_ms || c.from_close_ms !== observations.price.from_close_ms
    || c.to_close_ms !== observations.price.to_close_ms || c.to_close_ms-c.from_close_ms !== FOUR
    || [four,daily].some((v)=>v?.series?.asset !== asset || v?.series?.product !== product)) return empty("condition_context_scope_invalid");
  const current={four_hour:publishedFrame(four,observations.retests),daily:publishedFrame(daily)};
  const currentHistory=comparePriceConditions({four_hour:c.previous_four_hour,daily:c.previous_daily},current,compare,{asOf});
  const historical=c.historical;
  const knownInputs=historical?.status === "ready" && clock(historical.as_of) === c.to_close_ms-1
    && /^research-attempt:[0-9a-f]{32}$/.test(historical.four_hour_attempt_id)
    && /^research-attempt:[0-9a-f]{32}$/.test(historical.daily_attempt_id)
    ? comparePriceConditions({four_hour:historical.four_hour,daily:historical.daily},current,compare,
      {asOf,basis:"known_published_inputs",inputRelation:c.previous_input_relation}) : missing("historical_conditions_unavailable");
  const references=[f.snapshot_id,d?.snapshot_id,...[historical?.four_hour,historical?.daily].map((x)=>x?.source_snapshot_id),
    historical?.four_hour_attempt_id,historical?.daily_attempt_id].filter(Boolean);
  return {version:CONDITION_TRANSITION_VERSION,scope:"closed_price_conditions_only",status:currentHistory.status,
    text:currentHistory.text || "",currentHistory,knownInputs,previousInputRelation:c.previous_input_relation,
    references:[...new Set(references)]};
}
