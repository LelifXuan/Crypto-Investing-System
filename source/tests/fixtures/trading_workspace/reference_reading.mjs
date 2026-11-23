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
let input=JSON.parse(readFileSync(root+"/tests/fixtures/trading_workspace/contract_v1_normal.json","utf8"));
input.instrument_id="btc-usdt-perp";input.horizon="daily";input.references=refs;
let selection=view.resolveWorkspaceSelection(input,view.parseWorkspaceUrlState({pathname:"/crypto",search:"?horizon=daily&instrument=btc-usdt-perp"}));
let html=view.renderWorkspaceShell(input,selection,{phase:"ready"});
for(const text of ["均线趋势","MACD 动量","收敛三角形","高点下移，低点抬高","抬高低点仍在延续","突破确认位"]) assert(html.includes(text),text);
for(const text of ["证据一级分组","首次可知","来源版本","条已发布观测","不代表成交","区间高低为","不替代市场方向","近20根区间"]) assert(!html.includes(text),text);
assert(html.includes("tws-pattern-region") && html.includes("tws-candle"),"structure geometry and candles rendered");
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
const notices=view.collectGapNotices({gaps:["short_tool_missing","candle_stale"],structure_source:"unconfirmed",structure_reason:"series_timeframe_not_supported"});
const gapHtml=view.renderGapNotices(notices);
assert(gapHtml.includes("行情已过期"));
assert(!gapHtml.includes("short_tool_missing") && !gapHtml.includes("series_timeframe_not_supported"));
assert(!gapHtml.includes("tws-notice\""));
