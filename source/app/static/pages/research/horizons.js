// Separate horizons, never multiply indicator votes or invent position sizes.
import { priceView, researchProfile } from "./model.js";
import { classifyPrimarySystems } from "./primary_context.js";

const known = (v) => ["up", "down"].includes(v);
const side = (v) => v === "up" ? "long" : v === "down" ? "short" : "unknown";
const directionName = (v) => ({up:"偏多",down:"偏空",mixed:"纠缠",unknown:"—"})[v];
const periodName = {"1w":"周线","1d":"日线","4h":"4H"};
const blank = "—";

function price(value) {
  const match = /^(\d+)(?:\.(\d+))?$/.exec(String(value));
  if (!match) return blank;
  const fraction = (match[2] || "").padEnd(3,"0");
  const cents = BigInt(match[1]) * 100n + BigInt(fraction.slice(0,2)) + (fraction[2] >= "5" ? 1n : 0n);
  return `${cents / 100n}.${String(cents % 100n).padStart(2,"0")}`;
}

function levels(row, entries) {
  if (row.pathSide === "unknown" || row.blocked) return {next:blank,invalidation:blank};
  const up = row.pathSide === "long", name = periodName[row.timeframe];
  const boundary = entries.find((p) => p.role === (up ? "resistance" : "support"));
  const invalidation = entries.find((p) => p.role === (up ? "support" : "resistance"));
  return {next:boundary ? `${name}收盘${up ? "收复" : "失守"} ${price(boundary.price)} USDT，再核验${up ? "回踩承接" : "反抽受阻"}` : blank,
    invalidation:invalidation ? `${name}收盘${up ? "失守" : "收复"} ${price(invalidation.price)} USDT` : blank};
}

export function horizonHierarchy(state, reading) {
  const daily = priceView(state,state.asset,"1d"), four = priceView(state,state.asset,"4h");
  const observed = state.observations, week = observed?.weekly_context;
  const cutoff = Date.parse(state.data?.generated_at);
  const published = reading.availability === "published";
  const weeklyKnown = published && !state.observationsError && observed?.snapshot_id === four?.snapshot?.snapshot_id
    && Date.parse(observed.as_of) === cutoff && week?.formula_version === (researchProfile(daily?.trend_systems)?.price === "crypto-price-v3" ? "complete-utc-week-ema-v2" : "complete-utc-week-ema-v1")
    && week.source_snapshot_id === daily?.snapshot?.snapshot_id && week.source_input_hash === daily?.snapshot?.analysis?.input_hash
    && week.source_series?.asset === state.asset && week.source_series?.product === state.product
    && week.source_series?.timeframe === "1d" && week.closed_by_ms <= cutoff && week.event_time_ms <= cutoff
    && week.status === "ready";
  const contexts = [weeklyKnown ? {ema:week.ema_direction,vegas:week.vegas_direction} : {ema:"unknown",vegas:"unknown"},
    ...[daily,four].map((view) => published && view?.status === "ready" && view.snapshot?.analysis.event_time_ms <= cutoff
      ? classifyPrimarySystems(view.trend_systems) : {ema:"unknown",vegas:"unknown"})];
  const primary = known(contexts[0].ema) ? contexts[0].ema : known(contexts[1].ema) ? contexts[1].ema : "unknown";
  const tactical = known(contexts[1].ema) && known(primary) && contexts[1].ema !== primary ? contexts[1].ema : "unknown";
  const focus = reading.primaryContext?.focus;
  const rows = ["1w","1d","4h"].map((timeframe,index) => {
    const context = contexts[index], direction = context.ema, vegas = context.vegas;
    const filter = vegas === "up" ? "no_short" : vegas === "down" ? "no_long" : "none";
    const pathSide = index === 2 && ["long","short"].includes(focus) ? focus : side(direction);
    const blocked = pathSide === "long" && filter === "no_long" || pathSide === "short" && filter === "no_short";
    const displayDirection = index === 2 && pathSide !== "unknown" ? pathSide === "long" ? "up" : "down" : direction;
    const role = !known(displayDirection) ? "unknown" : index === 0 || index === 1 && !known(contexts[0].ema) ? "primary"
      : index === 2 ? "timing" : direction === primary ? "aligned" : "countertrend";
    const roleName = role === "primary" ? index === 0 ? "长期主线" : "日线主线" : role === "aligned" ? "顺主线波段"
      : role === "countertrend" ? "逆主线波段" : role === "timing" ? known(contexts[1].ema) && displayDirection !== contexts[1].ema
        ? displayDirection === "up" ? "逆日线反弹" : "逆日线回调"
        : displayDirection !== direction && known(direction) ? "反转时机" : "入场时机" : blank;
    const row = {timeframe,role,direction,vegas,filter,blocked,pathSide,
      title:known(displayDirection) ? `${roleName} · ${directionName(displayDirection)}${blocked ? " · VEGAS过滤" : ""}` : blank,
      eventTime:index === 0 ? weeklyKnown ? week.event_time_ms : null : [daily,four][index-1]?.snapshot?.analysis.event_time_ms ?? null};
    const anchors = index === 0 ? weeklyKnown ? week.key_levels : [] : [daily,four][index-1]?.snapshot?.analysis.key_levels || [];
    const result = levels(row,anchors);
    if (index === 2 && pathSide !== "unknown" && !blocked) {
      const scenario = reading.scenarios.find((p) => p.side === pathSide);
      if (scenario && scenario.status !== "vegas_filtered") {
        result.next = scenario.trigger ? scenario.next : blank;
        result.invalidation = scenario.invalidation ? scenario.invalidationText : blank;
      }
    }
    const path = index === 2 ? reading.scenarios.find((p) => p.side === pathSide) : null;
    const assessment = index !== 2 || pathSide === "unknown" ? "" : ({
      structure_and_participation:"结构与主动成交参与共同支持",structure_observed:"已出现结构条件，资金参与待核验",
      price_and_participation:"量价与主动成交参与支持，等待结构",participation_observed:"已有主动成交参与，等待结构",
      challenged:"量价或资金证据反对该路径",invalidated:"本轮结构已失效",vegas_filtered:"该方向受VEGAS过滤",
      conditions_incomplete:"—"})[path?.research?.state] || "—";
    return {...row,...result,assessment:assessment && assessment !== "—" ? `${pathSide === "long" ? "多头" : "空头"}：${assessment}` : assessment,structureStatus:path?.status || "unknown"};
  });
  const weekSide = contexts[0].ema, daySide = contexts[1].ema;
  const regime = known(weekSide) && known(daySide) ? weekSide === daySide ? `aligned_${weekSide}` : `long_${weekSide}_short_${daySide}`
    : known(daySide) ? `daily_${daySide}` : "unresolved";
  const summary = known(weekSide) && known(daySide) ? weekSide === daySide ? `${weekSide === "up" ? "多头" : "空头"}主线，日线顺势`
    : weekSide === "up" ? "长多短空，主多辅空" : "长空短多，主空辅多"
    : known(weekSide) ? `周线${directionName(weekSide)}` : known(daySide) ? `日线${directionName(daySide)}` : known(contexts[2].ema) ? `4H${directionName(contexts[2].ema)}` : rows[2].pathSide !== "unknown" ? `4H${rows[2].pathSide === "long" ? "多头" : "空头"}路径` : blank;
  const primaryRow = known(weekSide) ? rows[0] : rows[1];
  const title = primaryRow.blocked ? `${periodName[primaryRow.timeframe]}${directionName(primaryRow.direction)}，受VEGAS过滤`
    : rows[1].blocked && known(tactical) ? `${weekSide === "up" ? "多头" : "空头"}主线；日线反向路径受VEGAS过滤` : summary;
  return {version:"horizon-hierarchy-v1",regime,title,primarySide:primaryRow.blocked ? "unknown" : side(primary),tacticalSide:rows[1].blocked ? "unknown" : side(tactical),rows};
}

export function applyHorizonHierarchy(reading,state) {
  const h = horizonHierarchy(state,reading);
  reading.horizonContext = h;
  // Old capture modules remain exact. Current UI and current captures omit
  // blanket permission prose while preserving actual filters and invalidations.
  reading.boundary = "";
  reading.scenarios = reading.scenarios.map((p) => ({...p,relation:""}));
  if (reading.situation) reading.situation.boundary = "";
  if (reading.availability !== "published") return reading;
  const oldTitle = reading.title, oldImplication = reading.implication;
  const hard = ["structure_conflict","setup_invalidated","trend_structure_challenged"].includes(reading.situation?.id);
  if (h.title !== blank) {
    reading.title = `${h.title}；${h.rows[2].title === blank ? "4H —" : h.rows[2].title}`;
    const groups = reading.situation?.groups || {};
    const classic = groups.classic?.fourHour;
    const otherConflict = (reading.situation?.conflicts || []).find((text) => text && text !== groups.flow?.conflict);
    const blocked = h.rows.filter((r) => r.blocked).map((r) => `${periodName[r.timeframe]}${r.direction === "up" ? "多头" : "空头"}受该周期VEGAS过滤`);
    reading.implication = hard ? oldImplication : [blocked.join("；"),
      ["above","at_upper","inside","at_lower","below"].includes(classic?.state) ? `4H ${classic.text}` : "",
      reading.primaryContext?.priceContext?.state !== "unknown" ? reading.primaryContext?.priceContext?.text : "",
      reading.regime === "aligned_pullback" ? oldTitle : "",groups.flow?.conflict,otherConflict].filter(Boolean).join("；") || blank;
    // Respect the existing event/structure priority, rather than replacing an
    // invalidation or event window with an attractive lower-timeframe trigger.
    if (!hard && reading.situation?.nextCheck?.kind !== "event") reading.next = h.rows[2].next;
    reading.situation.title = reading.title;
    reading.situation.explanation = reading.implication;
    reading.situation.next = reading.next;
    if (reading.situation.nextCheck) reading.situation.nextCheck.text = reading.next;
  } else {
    const groups = reading.situation?.groups || {};
    const meaningful = hard || ["above","at_upper","inside","at_lower","below"].includes(groups.classic?.fourHour?.state)
      || groups.flow?.state === "observed";
    reading.title = meaningful ? oldTitle : blank;
    reading.implication = meaningful ? oldImplication : blank;
    if (!hard && reading.situation?.nextCheck?.kind !== "event") reading.next = blank;
  }
  if (known(h.rows[0].direction) && known(h.rows[1].direction) && h.rows[0].direction !== h.rows[1].direction
    || h.rows.some((row) => row.role === "primary" && row.blocked)) reading.tone="neutral";
  if (reading.situation) {
    if (reading.situation.nextCheck) reading.situation.nextCheck.text=reading.next;
    reading.situation.title=reading.title;
    reading.situation.explanation=reading.implication;
    reading.situation.next=reading.next;
  }
  reading.reasons.unshift({id:"horizon_hierarchy",label:"交易级别与主次",text:`周线 ${directionName(h.rows[0].direction)}；日线 ${directionName(h.rows[1].direction)}；4H ${directionName(h.rows[2].direction)}。${h.title}。各周期使用自身结构边界与VEGAS过滤。4H证据：${oldTitle}`,refs:reading.inputIds,time:state.data?.generated_at});
  return reading;
}
