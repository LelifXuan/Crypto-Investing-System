// Bridge already validated published projections into the finite classifier.
// No source fetching, quote arithmetic, DOM reads, or parsing display prose.
import { researchProfile, priceView } from "./model.js";
import { flowReading, scopedObservations, windowReading } from "./observations.js";
import { buildMomentumInput } from "./momentum.js";
import { buildClassicInput } from "./classic.js";
import { buildIndicatorContextInput } from "./indicator_context.js";

const trendDirection = (view) => {
  const s = view?.trend_systems;
  if (!s || s.ema_maturity !== "ready" || s.vegas_maturity !== "ready") return "unknown";
  if (researchProfile(s)?.arrangement && s.history_contiguous !== true) return "unknown";
  // Complete, opposing EMA/VEGAS arrays are known disagreement, not missing
  // observations. Keep this normalization aligned with price-condition deltas.
  if (["mixed","conflict"].includes(s.combined_direction)) return "mixed";
  if (s.confirmed !== true || s.ema_direction !== s.combined_direction || s.vegas_direction !== s.combined_direction) return "unknown";
  return ({bullish_alignment:"up", bearish_alignment:"down"})[s.combined_direction] || "unknown";
};

function structureInput(reading) {
  const group = {availability:"current", long:"unknown", short:"unknown", eventTimes:{}, challenge:reading.regime === "structure_challenge"};
  for (const episode of reading.scenarios || []) {
    if (!["long", "short"].includes(episode.side)) continue;
    const proof = episode.structuralObservation;
    if (!proof?.current) continue;
    group[episode.side] = ({waiting_break:"unbroken", waiting_retest:"breakout",
      retest_latest:"retest", retest_held:"held", invalidated:"invalidated"})[proof.status] || "unknown";
    const stamp = proof.status === "invalidated" ? proof.invalidated_close_ms
      : ["retest_latest", "retest_held"].includes(proof.status) ? proof.retest_close_ms : proof.breakout_close_ms;
    if (Number.isSafeInteger(stamp)) group.eventTimes[episode.side] = stamp;
  }
  return group;
}

function backgroundInputs(state, reading, compare, context, analysis) {
  const missing={availability:"missing"};
  const background={etf:missing, calendar:context.calendar?.signal || missing,
    liquidity:context.liquidity?.signal || missing, onchain:context.onchain?.signal || missing,
    staking:context.staking?.signal || missing, withdrawals:context.withdrawals?.signal || missing,
    supplyPlan:missing, buyback:missing, macro:context.macro?.signals || {}, vegas:missing, fibonacci:missing};
  const auxiliary=reading.auxiliary || [];
  const etf=auxiliary.find((item)=>item.id === "etf");
  const record=state.coinglass?.asset === state.asset ? state.coinglass.sources?.find((s)=>s.metric === "etf")?.record : null;
  if (etf && record?.fact_id === etf.factId) background.etf={availability:etf.current ? "current" : "stale", direction:compare(record.fact.values?.net_flow_usd,"0")};
  const plan=auxiliary.find((item)=>item.id === "schedule" && item.current);
  if (state.asset === "HYPE" && plan) {
    const day=new Date(Date.parse(state.data.generated_at)).toISOString().slice(0,10);
    const node=state.evidence?.supply_schedule?.nodes?.find((n)=>n.scheduled_date>=day);
    if (node) background.supplyPlan={availability:"current",state:"planned_unlock",sameDay:node.scheduled_date===day};
  }
  const buyback=auxiliary.find((item)=>item.id === "public" && item.current);
  if (state.asset === "HYPE" && buyback) background.buyback={availability:"current",state:"single_gross_buyback"};
  const contacts=context.contacts || [];
  if (contacts.length) background.vegas={availability:"current",state:"channel_contact",channels:[...new Set(contacts.map((c)=>c.channel).filter((c)=>["fast","slow"].includes(c)))]};
  if (context.fib) background.fibonacci={availability:"current",state:context.fib.status === "ready" ? "price_reference" : "invalid_or_incomplete"};
  if (background.withdrawals.availability === "current") background.withdrawals={...background.withdrawals,sameWindow:background.withdrawals.windowEnd === analysis.event_time_ms};
  return background;
}

export function buildSituationInput(state, reading, compare, context={}) {
  const availability = ({published:"current", last_known:"stale", missing:"missing", unverified:"unverified"})[reading.availability] || "unverified";
  const unknown = {availability:"missing"};
  const input = {availability, trend:unknown, structure:unknown, activity:unknown,
    volatility:unknown, flow:unknown, costs:unknown, liquidation:unknown, position:unknown, background:{},
    identity:{asset:state.asset, product:state.product, timeframe:"4h", asOf:state.data?.generated_at},
    references:[...(reading.inputIds || [])]};
  if (availability !== "current") return input;
  const day = priceView(state, state.asset, "1d"), four = priceView(state, state.asset, "4h");
  const analysis = four?.snapshot?.analysis;
  input.trend = {availability:"current", daily:trendDirection(day), fourHour:trendDirection(four)};
  input.structure = structureInput(reading);
  if (!analysis || four.status !== "ready") return input;
  input.background=backgroundInputs(state,reading,compare,context,analysis);
  const fastPeriod = researchProfile(four.trend_systems)?.periods[0];
  const relativeToFastEMA = compare(analysis.close, analysis.ema?.[fastPeriod]?.value);
  const expectedPosition = ({"1":"above", "-1":"below", "0":"at"})[String(relativeToFastEMA)];
  if (expectedPosition && four.trend_systems?.[`price_vs_ema${fastPeriod}`] === expectedPosition) input.position = {availability:"current", fastPeriod, relativeToFastEMA};
  // Compare only exact decimal fields from the canonical closed-price input.
  const volume = compare(analysis.quote_volume_ratio_20, "0");
  if (volume === 0 || volume === 1) input.activity = {availability:"current", ratioToPrior20:compare(analysis.quote_volume_ratio_20, "1")};
  const natr = compare(analysis.natr_14, "0");
  if (natr === 0 || natr === 1) input.volatility = {availability:"current", levelObserved:true};
  const scoped = scopedObservations(state, compare);
  input.momentum=buildMomentumInput(state,compare,scoped);
  input.classic=buildClassicInput(state,compare,scoped);
  input.indicatorContext=buildIndicatorContextInput(state,compare,scoped);
  const validatedFlow = flowReading(state, compare, scoped);
  if (scoped?.current && validatedFlow.record && scoped.bundle.flow?.status === "ready" && !state.priceReadError) {
    const {price, flow} = scoped.bundle, values = validatedFlow.record.fact.values;
    input.flow = {availability:"current", price:compare(price.after_close, price.before_close),
      spot:compare(values.spot_buy_usd, values.spot_sell_usd),
      swap:compare(values.swap_buy_usd, values.swap_sell_usd),
      oi:compare(values.oi_after_coin, values.oi_before_coin),
      references:[validatedFlow.record.fact_id, flow.publication_attempt_id]};
  }
  const window = windowReading(state, compare);
  for (const metric of ["funding","liquidation"]) {
    const item=reading.auxiliary?.find((row)=>row.id === metric && row.current);
    const record=state.coinglass?.asset === state.asset ? state.coinglass.sources?.find((s)=>s.metric === metric)?.record : null;
    if (!item || !record || item.factId !== record.fact_id) continue;
    const values=record.fact.values;
    if (metric === "funding") input.costs={availability:"current",level:compare(values?.close,"0"),change:null};
    if (metric === "liquidation" && [values?.aggregated_long_liquidation_usd,values?.aggregated_short_liquidation_usd].every((v)=>[0,1].includes(compare(v,"0")))) input.liquidation={availability:"current",totalChange:null,
      side:compare(values.aggregated_long_liquidation_usd,values.aggregated_short_liquidation_usd),
      reportedZero:compare(values.aggregated_long_liquidation_usd,"0") === 0 && compare(values.aggregated_short_liquidation_usd,"0") === 0};
  }
  for (const slot of window.sources || []) {
    if (!scoped?.current || slot.availability !== "ready") continue;
    // windowReading validated source/asset/scope/unit, publication and clocks.
    const before = slot.before?.fact?.values, after = slot.after?.fact?.values;
    if (slot.slot === "funding") input.costs = {availability:"current",
      level:compare(after?.close, "0"), change:compare(after?.close, before?.close),
      historicalPercentile:"unavailable", references:[slot.before.fact_id, slot.after.fact_id]};
    if (slot.slot === "liquidation") input.liquidation = {availability:"current",
      totalChange:compare(slot.delta, "0"),
      side:compare(after?.aggregated_long_liquidation_usd, after?.aggregated_short_liquidation_usd),
      reportedZero:compare(after?.aggregated_long_liquidation_usd, "0") === 0 && compare(after?.aggregated_short_liquidation_usd, "0") === 0,
      references:[slot.before.fact_id, slot.after.fact_id]};
  }
  return input;
}
