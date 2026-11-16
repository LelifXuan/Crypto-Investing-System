import { escapeHtml } from "../../core/dom.js";
import { selectedDivergence } from "./divergence_context.js";
import { matchesParticipationContext, classifyParticipation } from "./participation_context.js";
import { matchesParticipationTrace } from "./participation_reads.js";
import { macroMicros } from "./macro_release_context.js";

// Keep quantities, coverage, lifecycle and source clocks; trim repeated method prose.
function participationText(value){
  return String(value ?? '')
    .replaceAll('，仅比较端点存量，不据此判断多空。','。')
    .replaceAll('；到期不等于交易亏损。','。');
}
const labels={obv:'OBV',spot_cvd:'现货CVD',swap_cvd:'合约CVD',quantity_oi:'数量OI'};
export function participationReadingHTML(context){
  return `<div class="research-compression-periods">${['fourHour','daily'].map(key=>{
    const r=context[key];
    return `<div class="research-compression-period" data-participation-period="${key}"><p>${escapeHtml(r.focus)}</p>${r.pairs.map(p=>`<div class="research-participation-pair"><b>${escapeHtml(p.label)}</b>${['anchorText','lifecycleText','obvText','spotText','swapText','oiText','clockText'].map(k=>`<p>${escapeHtml(participationText(p[k]))}</p>`).join('')}</div>`).join('')}<p>${escapeHtml(r.noteText)}</p></div>`;
  }).join('')}</div><p>${escapeHtml(context.sourceText)}</p>`;
}
export function participationPanel(state){
  const divergence=selectedDivergence(state),legacy=Boolean(divergence&&state.divergenceTrace?.frame?.status==='ready'&&state.divergenceTrace.frame.snapshot_id===state.chart?.snapshot_id);
  const trace=matchesParticipationTrace(state.participationTrace,state)?state.participationTrace:null;
  const tf=state.timeframe,obv=trace?.[tf==='1d'?'daily':'four_hour'];
  const available=Boolean(obv&&state.chart?.snapshot_id===obv.snapshot_id&&state.chart?.input_hash===obv.input_hash
    &&(obv.points.length||tf==='4h'&&['spot_cvd','swap_cvd','quantity_oi'].some(k=>trace[k].points.length)));
  const active=available&&(state.participationActive||!legacy);
  const mode=tf==='1d'||!labels[state.participationMode]?'obv':state.participationMode;
  const frame=mode==='obv'?obv:trace?.[mode];
  const context=matchesParticipationContext(state.participation,state)?state.participation:null;
  const comparisons=context?.[tf==='1d'?'daily':'four_hour'];
  const roles=['support','resistance'].map(role=>comparisons?.pairs.filter(p=>p.first.role===role).at(-1)).filter(Boolean);
  const pair=roles.find(p=>p.first.role===state.participationRole)||[...roles].sort((a,b)=>a.second.open_ms-b.second.open_ms).at(-1)||null;
  const key=mode==='spot_cvd'?'spot':mode==='swap_cvd'?'swap':'oi';
  const paired=Boolean(pair&&(mode==='obv'||frame?.participation_input_hash===context?.[key].input_hash));
  const stale=Boolean(state.priceReadError||state.participationTraceError||trace&&macroMicros(trace.as_of)!==macroMicros(state.data?.generated_at));
  return {legacy,divergence,available,active,mode,frame,trace,pair:paired?pair:null,roles,stale,comparisonBound:Boolean(comparisons)};
}
export function indicatorPanelHTML(state){
  const p=participationPanel(state);
  if(!p.legacy&&!p.available)return '';
  const label=p.active?labels[p.mode]:state.divergenceMode==='rsi'?'RSI':'DIF与柱值';
  const modes=p.available?(state.timeframe==='1d'?['obv']:Object.keys(labels)):[];
  const buttons=`${p.legacy?['macd','rsi'].map(k=>`<button type="button" data-divergence-mode="${k}" aria-pressed="${!p.active&&state.divergenceMode===k}">${k.toUpperCase()}</button>`).join(''):''}${modes.map(k=>`<button type="button" data-participation-mode="${k}" aria-pressed="${p.active&&p.mode===k}">${labels[k]}</button>`).join('')}`;
  const open=state.divergencePane!==false;
  const caption=p.active?`${label} · ${p.mode==='obv'?(state.product==='SPOT'?state.asset:'张'):p.mode==='quantity_oi'?state.asset:'USD（供应方）'}${p.stale?' · 上次曲线':''}`:`锚点对照 · ${label} · 紫色背离 / 灰色对照${p.divergence?.histogram?.peak_kind!=='none'||p.divergence?.histogram?.area_kind!=='none'?' / 棕色柱波':''}${state.chart?.points?.[0]?.candle.ts_open>p.divergence?.first.open_ms?' · 前一锚点在窗口外':''}`;
  const controls=`<div class="research-divergence-tools" data-indicator-tools><span>${escapeHtml(caption)}</span><div class="research-segment" role="group" aria-label="指标副图">${buttons}<button type="button" data-divergence-pane aria-expanded="${open}">${open?'收起副图':'展开副图'}</button></div></div>`;
  if(!open)return controls;
  if(!p.active)return controls+`<canvas id="research-divergence-chart" class="research-divergence-chart" role="img" aria-label="${state.asset} ${state.timeframe} ${state.divergenceMode==='rsi'?'RSI':'MACD DIF与柱形'}，与价格相同时间锚点"></canvas>`;
  const pairControls=p.pair&&p.roles.length>1?`<div class="research-segment" role="group" aria-label="量能价格配对">${p.roles.map(pair=>`<button type="button" data-participation-role="${pair.first.role}" aria-pressed="${p.pair?.pair_id===pair.pair_id}">${pair.first.role==='support'?'最近低点配对':'最近高点配对'}</button>`).join('')}</div>`:'';
  const readable=p.frame?.points?.length>0;
  const note=p.mode==='obv'?'按收盘涨跌累计成交量。':p.mode==='quantity_oi'?'数量OI · 缺口断线。':'CVD分段累计，缺口后重置。';
  const pairNote=p.pair?`${p.pair.first.role==='support'?'低点':'高点'}配对；${state.chart?.points?.[0]?.candle.ts_open>p.pair.first.open_ms?'前一锚点在窗口外。':''}`:p.comparisonBound&&!p.roles.length?'本周期尚无合格价格配对。':'配对资料与曲线尚未共同绑定。';
  const reading=classifyParticipation(state)[state.timeframe==='1d'?'daily':'fourHour'];
  const pairReading=reading.pairs.find(pair=>pair.pairId===p.pair?.pair_id);
  const metricKey={obv:'obvText',spot_cvd:'spotText',swap_cvd:'swapText',quantity_oi:'oiText'}[p.mode];
  const comparison=pairReading?`<p data-participation-comparison>${escapeHtml(reading.status==='last_known'?'上次配对 · ':'')}${escapeHtml(pairReading.anchorText)} ${escapeHtml(pairReading[metricKey])}</p>`:'';
  return controls+`<div class="research-participation-note">${pairControls}<p>${escapeHtml(note)} ${escapeHtml(pairNote)} 紫：背离 · 灰：对照；OI不标背离。</p>${comparison}</div>${readable?`<div id="research-participation-readout" class="research-chart-readout" aria-live="off"></div><canvas id="research-participation-chart" class="research-divergence-chart" role="img" aria-describedby="research-participation-readout" aria-label="${state.asset} ${state.timeframe} ${labels[p.mode]}，与价格同时间坐标；在价格图使用左右键或点选查看数值"></canvas>`:`<p role="status" data-participation-empty>${p.frame?.status==='unsupported_precision'?'当前精度不支持绘制该曲线。':'当前价格窗口缺少该来源的有效数据；其他指标仍可切换。'}</p>`}`;
}
