import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
import {readFileSync} from "node:fs";
const root=process.argv[2];
const read=await import(pathToFileURL(root+"/app/static/pages/trading_workspace/reference_evidence.js"));
const view=await import(pathToFileURL(root+"/app/static/pages/trading_workspace/view.js"));
const api=await import(pathToFileURL(root+"/app/static/pages/trading_workspace/index.js"));
const original=await import(pathToFileURL(root+"/app/static/pages/analysis.js"));
const candle=(i)=>({instrument_id:"btc-usdt-perp",timeframe:"1d",source:"gateio:futures.candlesticks",
  ts_open:new Date(Date.UTC(2026,0,1+i)).toISOString(),open:String(100+i),high:String(102+i),low:String(99+i),close:String(101+i),volume:"100"});
const candles=Array.from({length:100},(_,i)=>candle(i));
const analysis={instrument_id:"btc-usdt-perp",timeframe:"1d",candles,cache_state:"ready",freshness_state:"fresh",core_indicator_series:{},secondary_indicator_series:{}};
const primary={display_role:"primary",renderable:true,display_name:"收敛三角形",status:"forming",direction_bias:"neutral",
  explanation:{status_text:"形态形成中",summary:"上下边界收敛，等待价格选择方向。",evidence:["高点下移，低点抬高"],key_levels:[{key:"breakout_confirm",label:"突破确认位",value:"205"}]},
  region:{polygon_points:[{time:candles[60].ts_open,price:"170"},{time:candles[99].ts_open,price:"200"},{time:candles[60].ts_open,price:"150"}]},
  lines:[{role:"upper_boundary",points:[{time:candles[60].ts_open,price:"170"},{time:candles[99].ts_open,price:"200"}]}]};
const structure={candles,cache_state:"ready",freshness_state:"fresh",snapshot:{instrument_id:"btc-usdt-perp",timeframe:"1d",systems:[{system:"swing",direction:"bullish",top_reasons:["抬高低点仍在延续"],status:"observed"}],classic_patterns:{version:"classic-pattern-region-v2",primary,candidates:[]},geometry:[]}};
const fulfilled=(value)=>({status:"fulfilled",value});
let refs=read.collectReferences({analysis:fulfilled(analysis),structure:fulfilled(structure)},{instrument:"btc-usdt-perp",horizon:"daily"});
assert.deepEqual(read.technicalReading(refs.analysis),original.readAnalysisEvidence(analysis, {includeCharts:true}),"same interpretation as indicator page");
assert.equal(read.structureReading(refs.structure).primary,primary);
assert.equal(read.structureReading(refs.structure).levels[0].label,"突破确认位");
const confirmed = {
  ...primary, id: "gold-triangle", status: "breakdown_confirmed",
  explanation: { ...primary.explanation, key_levels: [
    { key: "take_profit_2", label: "第二止盈位", value: "3716.64" },
  ] },
};
const projected = {
  ...structure,
  snapshot: { ...structure.snapshot, classic_patterns: { ...structure.snapshot.classic_patterns, primary: confirmed } },
  target_progress: { pattern_id: confirmed.id, second_target_closed_at: "2026-11-22T16:00:00Z" },
};
const reached = read.structureReading({ bundle: projected });
assert.equal(reached.primary, null);
assert.deepEqual(reached.levels, []);
assert.match(reached.view.history, /2026-11-22 16:00 UTC 到达第二止盈位/);
assert.equal(confirmed.explanation.key_levels[0].label, "第二止盈位");
assert.equal(read.structureReading({ bundle: { ...projected, target_progress: { pattern_id: "older" } } }).primary, confirmed);
const forming = { ...confirmed, status: "forming", direction_bias: "bearish",
  levels: { take_profit_2: "3900" },
  explanation: { ...confirmed.explanation, evidence: ["尚未跌破"], tooltip: "等待跌破",
    key_levels: [{ key: "take_profit_2", value: "3900", label: "第二止盈位" }] } };
const retraced = { ...projected, snapshot: { ...projected.snapshot,
  classic_patterns: { ...projected.snapshot.classic_patterns, primary: forming } },
  target_progress: { ...projected.target_progress, second_target_closed_at: null, confirmation_closed_at: "2026-11-01T16:00:00Z",
    confirmed_levels: { take_profit_2: "3716.643223562445" } } };
const shared = await import(pathToFileURL(root+"/app/static/pages/structureReading.js"));
const shortPeriod = { ...projected, candles: candles.slice(-39) };
const shortRead = read.structureReading({ bundle: shortPeriod });
assert.equal(shortRead.cards.find(c => c.key === "classic").state, "已收盘 39 / 40 根");
assert.match(shortRead.view.history, /到达第二止盈位/);
assert.match(shortRead.view.search, /日线经典图形历史不足/);
assert.equal(shared.shortClassicWindow(shortRead.view.snapshot, candles.slice(-40)), null);
assert.equal(shared.shortClassicWindow(shortRead.view.snapshot, []), null);
assert.equal(shared.shortClassicWindow(structure.snapshot, shortPeriod.candles), null);
const replayed = shared.primaryStructure(shared.structureSnapshotWithProgress(retraced));
assert.equal(replayed.status, "breakdown_confirmed");
assert.equal(replayed.levels.take_profit_2, "3716.643223562445");
assert.equal(replayed.explanation.key_levels[0].value, "3716.643223562445");
assert(!JSON.stringify(replayed.explanation).includes("等待跌破"));
assert.deepEqual(read.structureReading({ bundle: retraced }).primary, replayed);
assert(view.renderChartPanel({}, { references: { structure: { bundle: retraced } } })
  .includes('title="3716.643223562445">3,716.64</span>'));
const invalidated = { ...retraced, target_progress: { ...retraced.target_progress,
  second_target_closed_at: null, invalidated_closed_at: "2026-11-22T16:00:00Z" } };
const endedSelection = { references: { structure: { bundle: invalidated } } };
assert.equal(read.structureReading(endedSelection.references.structure).levels.length, 0);
assert.deepEqual(read.referenceChartSelection(endedSelection).structureOverlays, []);
const endedChart = view.renderChartPanel({}, endedSelection);
assert(endedChart.includes("形态已失效") && !endedChart.includes("结构与关键位"));
const higher = { timeframe: "1w", status: "active", snapshot: { ...structure.snapshot, timeframe: "1w" },
  candles: candles.slice(-8).map((row) => ({ ...row, timeframe: "1w" })) };
const expanded = { references: { structure: { bundle: { ...projected, higher_timeframe: higher } } } };
assert.equal(read.referenceChartSelection(expanded).priceCandles, higher.candles);
const monthlyBars = higher.candles.map((bar) => ({ ...bar, timeframe: "30d" }));
const monthReversal = { pattern_type: "double_bottom", display_name: "W 底", stage: "testing_second_extreme",
  levels: { neckline: "4679.8" }, anchors: monthlyBars.slice(0, 3).map((bar) => ({time:bar.ts_open,price:bar.low})) };
const monthly = { ...higher, timeframe: "30d", candles: monthlyBars, snapshot: { ...higher.snapshot,
  timeframe: "30d", classic_patterns: { ...higher.snapshot.classic_patterns, primary: null, reversals: [monthReversal] } } };
const monthSelection = {references:{structure:{bundle:{ ...projected, higher_timeframe: monthly }}}};
const shortParent = shared.currentStructureView({...shortPeriod, higher_timeframe: monthly});
assert.ok(shortParent.expanded);
assert.match(shortParent.search, /日线经典图形历史不足.*主图显示月线/);
assert.doesNotMatch(shortParent.search, /暂无有效形态/);
const shortWithParent = { ...shortPeriod, higher_timeframe: higher };
const activeChild = { ...shortWithParent, target_progress: null, snapshot: {...structure.snapshot,
  classic_patterns: { ...structure.snapshot.classic_patterns, primary: null, reversals: [monthReversal] } } };
assert.match(read.structureReading({bundle: activeChild}).cards.find(c=>c.key==="classic").title, /W 底/);
assert.equal(shared.currentStructureView(activeChild).expanded, false);
const monthChart = read.referenceChartSelection(monthSelection);
assert.equal(monthChart.priceCandles, monthlyBars);
assert.equal(monthChart.chartLabel, "月线 W 底 · 第二底试探中，尚未确认");
assert.deepEqual(monthChart.structureOverlays.find((g) => g.kind === "boundary").points, monthReversal.anchors);
assert.deepEqual(monthChart.priceReference.levels, [{label:"W 底颈线",price:"4679.8"}]);
assert.match(view.renderChartPanel({}, monthSelection), /W 底颈线/);
const oldWeek = { ...higher, is_stale: true, snapshot: { ...higher.snapshot,
  classic_patterns: { ...higher.snapshot.classic_patterns, primary: null,
    reversals: [{ ...monthReversal, stage: "confirmed", anchors: [] }] } } };
const withParent = (child, parent) => read.collectReferences({
  structure: fulfilled({ ...child, higher_timeframe: parent }),
}, { instrument: "btc-usdt-perp", horizon: "daily" });
const previousWeek = withParent(projected, oldWeek);
assert.equal(previousWeek.structure.state, "stale");
assert.match(read.structureReading(previousWeek.structure).view.search, /周线上次发布/);
assert.match(read.referenceChartSelection({ references: previousWeek }).chartLabel, /^上次发布 · 周线 W 底/);
assert.equal(withParent(structure, oldWeek).structure.state, "ready");
assert.equal(withParent(projected, { ...oldWeek, is_stale: false }).structure.state, "ready");
const noPattern = shared.currentStructureView({ ...projected, higher_timeframe: { timeframe: "1w", status: "no_pattern",
  swing_summary: "高点下移", last_closed_at: "2026-11-01T00:00:00Z", closed_bars: 52 } });
assert.equal(noPattern.candles, candles);
assert.match(noPattern.search, /周线也未识别出有效形态。周线摆动观察：高点下移/);
assert.match(noPattern.search, /52 根周线/);
assert.equal(shared.currentStructureView({ ...projected, higher_timeframe: { ...higher, candles } }).expanded, false);
let input=JSON.parse(readFileSync(root+"/tests/fixtures/trading_workspace/contract_v1_normal.json","utf8"));
input.instrument_id="btc-usdt-perp";input.horizon="daily";input.references=refs;
let selection=view.resolveWorkspaceSelection(input,view.parseWorkspaceUrlState({pathname:"/crypto",search:"?horizon=daily&instrument=btc-usdt-perp"}));
const higherHtml = view.renderWorkspaceShell(input, {...selection, references: expanded.references}, {phase:"ready"});
assert.match(higherHtml, /data-structure-search>[^<]*主图显示周线 K 线/);
let html=view.renderWorkspaceShell(input,selection,{phase:"ready"});
for(const text of ["均线趋势","MACD 动量","收敛三角形","高点下移，低点抬高","抬高低点仍在延续"]) assert(html.includes(text),text);
for(const text of ["证据一级分组","首次可知","来源版本","条已发布观测","不代表成交","区间高低为","不替代市场方向","近20根区间"]) assert(!html.includes(text),text);
assert(html.includes("tws-pattern-region") && html.includes("tws-reference-candle"),"structure preview includes geometry and candles");
const detailed = view.renderChartPanel(input, selection);
assert(detailed.includes("突破确认位"));
assert(detailed.includes("tws-pattern-region") && detailed.includes("tws-candle"),"price detail includes geometry and candles");
let stale=read.collectReferences({analysis:{status:"rejected",reason:Error("down")},structure:fulfilled({...structure,snapshot:{...structure.snapshot,instrument_id:"eth-usdt-perp"}})},{instrument:"btc-usdt-perp",horizon:"daily",previous:refs});
assert.equal(stale.analysis.bundle,analysis);assert.equal(stale.analysis.state,"stale");
assert.equal(stale.structure.bundle,structure);assert.equal(stale.structure.state,"stale");
let wrong=read.collectReferences({analysis:fulfilled({...analysis,timeframe:"4h"}),structure:fulfilled({...structure,snapshot:{...structure.snapshot,instrument_id:"eth-usdt-perp"}})},{instrument:"btc-usdt-perp",horizon:"daily"});
assert.equal(wrong.analysis.bundle,null);assert.equal(wrong.structure.bundle,null);
let ended=read.structureReading({bundle:{...structure,snapshot:{...structure.snapshot,classic_patterns:{version:"classic-pattern-region-v2",primary:{...primary,status:"expired"}}}}});
assert.equal(ended.levels.length,0,"ended shape cannot provide current levels");
let calls=[];let failures=new Set();
globalThis.fetch=async(url)=>{calls.push(url);if(failures.has("all") || [...failures].some(x=>url.includes(x))) throw Error("unavailable");
 let body=url.includes("/analysis/bundle")?analysis:url.includes("/structure/tab/bundle")?structure:url.includes("/context?")?{instrument_id:"btc-usdt-perp",horizon:"daily"}:input;
 return {ok:true,json:async()=>structuredClone(body)};
};
const args={pathname:"/crypto",horizon:"daily",instrument:"btc-usdt-perp",capabilities:{crypto:{daily:true}}};
let loaded=await api.loadWorkspacePayload(args);
for(const url of ["/analysis/bundle","/structure/tab/bundle","/opportunities?","/context?"]) assert(calls.some(x=>x.includes(url)),url);
assert.equal(loaded.payload.references.analysis.state,"ready");
failures.add("/analysis/bundle");failures.add("/context?");
loaded=await api.loadWorkspacePayload(args);
assert.equal(loaded.payload.references.analysis.state,"stale");assert.equal(loaded.payload.context_error,true);
assert.equal(loaded.payload.references.structure.state,"ready");
failures.add("all");await assert.rejects(api.loadWorkspacePayload(args),"all four endpoints fail honestly");
console.log("reference readers, geometry, identity, LKG, independent failures, four-endpoint failure: PASS");
const scope=await import(pathToFileURL(root+"/app/static/pages/structureReading.js"));
assert.deepEqual(scope.referenceScopeFromUrl("?instrument=btc-usdt-perp&timeframe=1w",[{id:"btc-usdt-perp"}],["1d","1w"]),{selectedInstrumentId:"btc-usdt-perp",selectedTimeframe:"1w"});
assert.deepEqual(scope.referenceScopeFromUrl("?instrument=unknown&timeframe=2h",[{id:"btc-usdt-perp"}],["1d","1w"]),{});

// Traditional weekly sources share the readers and retain OHLC while their
// structure task is missing. This must not produce invented shape levels.
const traditionalCandles=candles.map(row=>({...row,instrument_id:"xaut-usdt",timeframe:"1w"}));
const partial={candles:traditionalCandles,snapshot:null,cache_state:"missing",refresh_task_key:"structure:xaut"};
const partialRefs=read.collectReferences({analysis:fulfilled({instrument_id:"xaut-usdt",timeframe:"1w",candles:traditionalCandles}),structure:fulfilled(partial)},{instrument:"xaut-usdt",horizon:"weekly"});
assert.equal(partialRefs.structure.state,"missing");
assert.equal(partialRefs.structure.taskKey,"structure:xaut");
const fallback=read.referenceChartSelection({references:partialRefs});
assert.equal(fallback.priceCandles.length,100);
assert.equal(fallback.priceReference,null);
assert.equal(fallback.observations[0].value,traditionalCandles[0].close);
assert.equal(read.structureReading(partialRefs.structure).levels.length,0);

// A price-only window must never be described as paired geometry, carry
// unrelated order levels, or retain tasks for a different instrument.
const priceOnly = read.referenceChartSelection({ references: { structure: partialRefs.structure },
  plan: { protective_stop: "108" }, activeRow: { opportunity: {} } });
assert.equal(priceOnly.chartWindowSource, "structure_bundle");
assert.equal(priceOnly.plan, null);
assert.equal(priceOnly.activeRow, null);
assert.equal(read.referenceChartSelection({ references: refs }).chartWindowSource, "structure_bundle");
assert.match(view.renderChartPanel({}, { references: { structure: partialRefs.structure } }), /结构页行情/);
assert.equal(read.referenceChartSelection({references: {analysis: refs.analysis, structure: {
  bundle: {...structure, candles: candles.slice(-1)} }}}).chartWindowSource, "analysis_bundle");
const btcScope = {instrument: "btc-usdt-perp", horizon: "daily"};
const conflict = read.collectReferences({analysis:fulfilled({...analysis, timeframe:"4h", refresh_task_key:"wrong"}),
  structure:fulfilled({...structure, higher_timeframe:{...higher, timeframe:"4h",refresh_task_key:"wrong"}})},btcScope);
assert.equal(conflict.analysis.taskKey,null);
assert.equal(conflict.structure.higherTaskKey,null);
assert.equal(conflict.structure.bundle.higher_timeframe,null);
assert.match(view.failureReasonLabel("no_closed_candles"), /暂无已收盘 K 线/);
assert.match(view.failureReasonLabel("external_reads_disabled"), /外部行情读取已关闭/);
assert.match(view.failureReasonLabel("traditional_instrument_not_onboarded"), /尚未接入/);
assert.match(view.gapReasonLabel("candle_provisional_only"), /暂无可核验的收盘价/);
for (const instrument of ["xaut-usdt", "xqqq-usdt"]) {
  const rows = candles.map(row => ({...row, instrument_id:instrument, source:"okx:history-candles"}));
  const native = rows.map(row => ({...row, ts_open: row.ts_open.replace("T00:", "T16:")}));
  const asRefs = (data, previous) => read.collectReferences({
    analysis:fulfilled({...analysis, instrument_id:instrument, candles:data}),
    structure:fulfilled({...structure, snapshot:{...structure.snapshot,instrument_id:instrument},candles:data}),
  }, {instrument, horizon:"daily", previous});
  const utc = asRefs(rows);
  const independent = asRefs(native);
  assert.equal(read.hasPublishedChart(utc.structure),true);
  assert.equal(read.hasPublishedChart(independent.structure),false);
  const workspace = {references:independent, observations:[{event_time:rows[0].ts_open,value:"211"}]};
  const chart = read.referenceChartSelection(workspace);
  assert.equal(chart.chartWindowSource,"workspace");
  assert.equal(chart.observations,workspace.observations);
  assert.deepEqual(chart.structureOverlays,[]);
  assert.doesNotMatch(view.renderChartPanel({},workspace),/突破确认位|结构与关键位/);
  assert.match(view.renderReadings(workspace),/16:00 UTC/);
  const retained = asRefs(native,utc);
  assert.equal(retained.structure.state,"stale");
  assert.equal(retained.analysis.bundle,utc.analysis.bundle);
  assert.equal(retained.structure.bundle,utc.structure.bundle);
  for (const bad of [native.at(-1),rows.at(-2),{...rows.at(-1),source:"other"}]) {
    const mismatch = asRefs([...rows.slice(0,-1),bad]);
    assert.equal(mismatch.analysis.bundle,null);
    assert.equal(mismatch.structure.bundle,null);
  }
  const daily = (data, previous) => read.collectReferences({dailySma:fulfilled({
    instrument_id:instrument,timeframe:"1d",candles:data,core_indicator_series:{
      sma_50:data.map((_, i) => i === 99 ? "9999" : "150")
    }})},{instrument,horizon:"weekly",previous});
  assert.equal(daily(native).dailySma.bundle,null);
  const valid = daily(rows);
  const kept = daily(native,valid);
  assert.equal(kept.dailySma.state,"stale");
  assert.equal(kept.dailySma.bundle,valid.dailySma.bundle);
  const weeks = Array.from({length:60},(_,i)=>({...rows[i],timeframe:"1w",
    ts_open:new Date(Date.UTC(2024,0,1+7*i,16)).toISOString()}));
  const weekly = read.collectReferences({analysis:fulfilled({...analysis,instrument_id:instrument,
    timeframe:"1w",candles:weeks})},{instrument,horizon:"weekly"});
  const trend = read.technicalReading({...weekly.analysis,dailySma:valid.dailySma}, Date.parse(rows.at(-1).ts_open))[0];
  assert(trend.text.includes(rows.at(-2).ts_open.slice(0,10)),trend.text);
  assert.doesNotMatch(trend.text,/9999|9,999/);

  // A native day may carry a weekly pattern. The labelled comparison
  // stays daily, while the paired UTC chart is still allowed to expand.
  const parent = {...higher, candles:weeks, refresh_task_key:"weekly-task",
    snapshot:{...higher.snapshot, instrument_id:instrument}};
  const withoutPrimary = {...structure.snapshot, instrument_id:instrument,
    classic_patterns:{version:"classic-pattern-region-v2",primary:null,candidates:[]}};
  const withParent = (data, task = null) => read.collectReferences({structure:fulfilled({
    candles:data, snapshot:withoutPrimary, higher_timeframe:parent, refresh_task_key:task,
  })}, {instrument,horizon:"daily"});
  const comparison = withParent(native);
  assert.equal(comparison.structure.higherTaskKey,null);
  // The API can also mirror the higher task in the top-level receipt.
  const mirrored = withParent(native, "weekly-task").structure;
  assert.equal(mirrored.taskKey, null);
  assert.equal(mirrored.higherTaskKey, null);
  assert.equal(mirrored.state, "ready");
  assert.equal(withParent(native, "daily-task").structure.taskKey, "daily-task");
  assert.equal(withParent(rows, "weekly-task").structure.higherTaskKey, "weekly-task");
  assert.equal(read.structureReading(comparison.structure).view.expanded,false);
  assert.equal(read.structurePreviewSelection({references:comparison}).priceCandles,native);
  const comparisonHtml = view.renderReadings({references:comparison});
  assert.match(comparisonHtml,/data-ws-coverage>OKX · 结构页行情 · 100 根日线/);
  assert.doesNotMatch(comparisonHtml,/收敛三角形|周线 K 线/);
  const expandedDay = {references:withParent(rows)};
  assert.equal(read.referenceChartSelection(expandedDay).priceCandles,weeks);
  assert.match(view.renderChartPanel({},expandedDay),/结构页行情 · 60 根周线/);

  // Count the actual window, not the 20-bar price range or the 80-bar
  // thumbnail. The latest close must agree with the raw crosshair price.
  for (const size of [21, 39, 40]) {
    const bars = weeks.slice(-size);
    bars[bars.length-1] = {...bars.at(-1),open:"3552",high:"3554",low:"3551",close:"3552.800041"};
    const references = read.collectReferences({
      analysis:fulfilled({...analysis,instrument_id:instrument,timeframe:"1w",candles:bars}),
      structure:fulfilled({snapshot:{...withoutPrimary,timeframe:"1w"},candles:bars}),
    },{instrument,horizon:"weekly"});
    const selected = {references, horizon:"weekly", priceReference:{bar_count:20}};
    const preview = view.renderReadings(selected);
    assert(preview.includes(`data-ws-coverage>OKX · 技术指标页行情 · ${size} 根周线`));
    assert(preview.includes(`data-ws-coverage>OKX · 结构页行情 · ${size} 根周线`));
    assert.equal(preview.includes("data-ws-short-history"),size<40);
    const detail = view.renderChartPanel({freshness:{last_bar_open:bars.at(-1).ts_open}},selected);
    assert(detail.includes(`data-ws-price-source="structure_bundle">OKX · 结构页行情 · ${size} 根周线`));
    assert.match(detail,/最新收盘 3552\.800041 · K线开盘/);
  }
}
let upperReads = 0;
const tracked = [];
globalThis.fetch = async (url) => {
  let body = input;
  if (url.includes("/structure/tab/bundle")) {
    upperReads++;
    body = upperReads === 1 ? { ...projected, refresh_task_key: "local",
      higher_timeframe: { timeframe: "1w", status: "pending", refresh_task_key: "higher" } }
      : { ...projected, higher_timeframe: higher };
  } else if (url.includes("/precompute/tasks/")) {
    const taskUrl = new URL(url, "http://localhost");
    assert.equal(taskUrl.searchParams.get("wait_ms"), "1500");
    tracked.push(taskUrl.pathname.split("/").at(-1));
    body = { status: "success" };
  } else if (url.includes("/analysis/bundle")) body = analysis;
  return { ok: true, json: async () => structuredClone(body) };
};
const refreshed = await api.loadWorkspacePayload(args);
assert.deepEqual(tracked.sort(), ["higher", "local"]);
assert.equal(upperReads, 2);
assert.equal(read.structureReading(refreshed.payload.references.structure).view.expanded, true);
// An unresolved parent job must not hide a completed local structure.
let releaseHigher;
const upperHeld = new Promise(resolve => { releaseHigher = resolve; });
let localReads = 0;
let visibleBeforeHigher = false;
globalThis.fetch = async url => {
  let body = input;
  if (url.includes("/structure/tab/bundle")) {
    localReads++;
    const pending = { timeframe: "1w", status: "pending", refresh_task_key: "parent" };
    body = localReads === 1 ? { refresh_task_key: "local", higher_timeframe: pending }
      : { ...projected, higher_timeframe: localReads === 2 ? pending : higher };
  } else if (url.includes("/precompute/tasks/")) {
    if (url.includes("/parent?")) await upperHeld;
    body = { status: "completed" };
  } else if (url.includes("/analysis/bundle")) body = analysis;
  return { ok: true, json: async () => structuredClone(body) };
};
let resolveUpperPaint;
const upperPaint = new Promise(resolve => { resolveUpperPaint = resolve; });
await api.loadWorkspacePayload({...args, onReference: (kind, refs) => {
  if (kind !== "structure" || refs.structure.state !== "ready") return;
  if (localReads === 2) visibleBeforeHigher = true;
  if (localReads === 3) resolveUpperPaint();
}});
await new Promise(resolve => setImmediate(resolve));
assert(visibleBeforeHigher, "the local structure must not wait for a pending higher period");
releaseHigher();
await upperPaint;
assert.equal(localReads, 3);

const notices=view.collectGapNotices({gaps:["short_tool_missing","candle_stale"],structure_source:"unconfirmed",structure_reason:"series_timeframe_not_supported"});
const gapHtml=view.renderGapNotices(notices);
assert(gapHtml.includes("行情已过期"));
assert(!gapHtml.includes("short_tool_missing") && !gapHtml.includes("series_timeframe_not_supported"));
assert(!gapHtml.includes("tws-notice\""));
