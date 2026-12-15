import { researchProfile } from "./model.js";
import { drawDivergenceAnchors } from "./divergence_chart.js";
import { drawParticipationAnchors } from "./participation_chart.js";
import { createPriceAxis, layoutPriceLabels } from "./chart_scale.js";
import { drawClassic } from "./chart_classic.js";
import { chartNumber, chartActivity, fibColor } from "./chart_presentation.js";

// Keep the readout's nodes and numeric slots stable while the cursor moves.
// Only presentation changes: the original formatting, units and text survive.
function updateReadout(readout, values) {
  if (!readout.querySelector('[data-reading-field="clock"]')) {
    const fragment = document.createDocumentFragment();
    for (const [key, label] of [["clock", ""], ["open", " · 开 "], ["high", " 高 "], ["low", " 低 "], ["close", " 收 "], ["activity", " · "], ["volume", " "], ["unit", " "]]) {
      const group = document.createElement("span");
      group.className = "reading-readout-item";
      group.append(document.createTextNode(label));
      const value = document.createElement("span");
      value.dataset.readingField = key;
      value.className = key === "clock" ? "reading-clock" : ["activity", "unit"].includes(key) ? "reading-unit" : `reading-number${key === "volume" ? "" : " reading-number--price"}`;
      group.append(value);
      fragment.append(group);
    }
    readout.replaceChildren(fragment);
  }
  for (const [key, text] of Object.entries(values)) {
    const field = readout.querySelector(`[data-reading-field="${key}"]`);
    if (field.textContent !== text) field.textContent = text;
  }
}
// Number conversion is confined to canvas coordinates. Stored/API values stay
// exact decimal strings; this renderer never derives a trading direction.
export function drawResearchChart(canvas, chart, { divergence = null, participation = null, classic = null,classicStale = false,vegas = true, levels = [], cursor = null, scale = "linear", range = "indicators" } = {}) {
  if (!canvas || !chart?.points?.length) return;
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * dpr); canvas.height = Math.round(height * dpr);
  const ctx = canvas.getContext("2d"); if (!ctx) return;
  ctx.scale(dpr, dpr); ctx.clearRect(0, 0, width, height);
  const style = getComputedStyle(canvas);
  const color = (token, fallback) => style.getPropertyValue(token).trim() || fallback;
  const bull = color("--bull", "#34745f"), bear = color("--bear", "#a34f5f");
  const ink = color("--text-secondary", "#5f5968"), border = color("--border", "#d5dae2");
  const priceInk = color("--ink", "#252331");
  const points = chart.points, legacy = chart.technical?.systems?.formula_version === "ema-vegas-confirmation-v1";
  const primary = researchProfile(chart.technical?.systems)?.periods || [];
  const periods = vegas ? [...primary,...(legacy ? [] : [12]),144,169,576,676] : primary;
  const palette = {
    12: color("--research-ema-12", "#e99696"),
    [primary[0]]: color("--research-ema-fast", "#d9534f"),
    [primary[1]]: color("--research-ema-mid", "#d3aa18"),
    [primary[2]]: color("--research-ema-slow", "#3979d6"),
    144: "#977a9f", 169: "#977a9f", 576: "#708397", 676: "#708397",
  };
  const left = 10, right = width < 700 ? 108 : 184, top = 20, bottom = height - 100;
  const plotWidth = width - left - right, step = plotWidth / points.length;
  const candleValues = points.flatMap((point) => [Number(point.candle.high), Number(point.candle.low)]).filter(Number.isFinite);
  const emaValues = (selected) => points.flatMap((point) => selected.map((period) => point.ema[String(period)] == null ? NaN : Number(point.ema[String(period)]))).filter(Number.isFinite);
  const allValues = [...candleValues, ...emaValues(periods)];
  const fitValues = range === "price" ? [...candleValues, ...emaValues(primary)] : allValues;
  const axis = createPriceAxis(fitValues, scale, allValues);
  if (!axis) return;
  const { min, max } = axis;
  const y = (value) => top + axis.fraction(value) * (bottom - top);
  const x = (index) => left + step * (index + .5);
  ctx.font = "12px 'Segoe UI',sans-serif";
  ctx.strokeStyle = border; ctx.lineWidth = .6; ctx.fillStyle = ink;
  for (let i = 0; i <= 4; i++) {
    const value = axis.tick(i / 4), lineY = y(value);
    ctx.beginPath(); ctx.moveTo(left, lineY); ctx.lineTo(width - right, lineY); ctx.stroke();
    ctx.textAlign = "right";
    ctx.fillText(chartNumber(value), width - right - 6, lineY - 4);
    ctx.textAlign = "left";
  }
  ctx.save(); ctx.beginPath(); ctx.rect(left, top, plotWidth, bottom - top); ctx.clip();
  const duration=points[1].candle.ts_open-points[0].candle.ts_open;
  const classicGeometry=drawClassic(ctx,classic,points,{y,left,right:width-right,top,stale:classicStale,
    xForTime:(time)=>x((time-points[0].candle.ts_open)/duration)});
  canvas.dataset.classicGeometry=classicGeometry ? JSON.stringify(classicGeometry) : "";
  points.forEach((point, index) => {
    const bar = point.candle, up = Number(bar.close) >= Number(bar.open);
    ctx.strokeStyle = ctx.fillStyle = up ? bull : bear;
    ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(x(index), y(Number(bar.high))); ctx.lineTo(x(index), y(Number(bar.low))); ctx.stroke();
    ctx.fillRect(x(index) - Math.max(1, step * .56) / 2, Math.min(y(Number(bar.open)), y(Number(bar.close))), Math.max(1, step * .56), Math.max(1, Math.abs(y(Number(bar.open)) - y(Number(bar.close)))));
  });
  // Filled channel areas encode the space between the two EMA boundaries.
  if (vegas) [[144,169,"#977a9f"],[576,676,"#708397"]].forEach(([a,b,shade])=>{
    const valid = points.map((point,i)=>({i,a:point.ema[String(a)],b:point.ema[String(b)]})).filter((p)=>p.a != null && p.b != null);
    if (!valid.length) return;
    ctx.beginPath(); valid.forEach((p,i)=>i ? ctx.lineTo(x(p.i),y(Number(p.a))) : ctx.moveTo(x(p.i),y(Number(p.a))));
    [...valid].reverse().forEach((p)=>ctx.lineTo(x(p.i),y(Number(p.b))));
    ctx.closePath(); ctx.fillStyle = shade; ctx.globalAlpha = .12; ctx.fill(); ctx.globalAlpha = 1;
  });
  periods.forEach((period) => {
    ctx.strokeStyle = palette[period]; ctx.lineWidth = period === 12 ? 3 : primary.includes(period) ? 1.35 : 1;
    ctx.globalAlpha = period === 12 ? .55 : 1;
    ctx.setLineDash(period >= 576 ? [4, 3] : []); ctx.beginPath(); let started = false;
    points.forEach((point, index) => {
      const value = point.ema[String(period)];
      if (value === null || value === undefined) { started = false; return; }
      const px = x(index), py = y(Number(value));
      if (!started) ctx.moveTo(px, py); else ctx.lineTo(px, py); started = true;
    }); ctx.stroke(); ctx.globalAlpha = 1;
  });
  drawDivergenceAnchors(ctx,divergence,points,{x,y});
  drawParticipationAnchors(ctx,participation?.pair,points,{x,y,mode:participation?.mode});
  canvas.dataset.participationAnchors=JSON.stringify(participation?.pair?[participation.pair.first.open_ms,participation.pair.second.open_ms]:[]);
  canvas.dataset.divergenceEvent=divergence?.event_id||"";
  canvas.dataset.divergenceAnchors=JSON.stringify(divergence?[divergence.first.open_ms,divergence.second.open_ms]:[]);
  const annotations = [];
  const fib = chart.technical?.fibonacci;
  if (fib?.status === "ready") fib.levels.forEach((level)=>{
    if (level.kind === "extension" && fib.extension_status !== "ready") return;
    const price = Number(level.price); if (price < min || price > max) return;
    ctx.strokeStyle = fibColor(level.ratio); ctx.lineWidth = .7; ctx.setLineDash([2,5]);
    ctx.beginPath(); ctx.moveTo(left,y(price)); ctx.lineTo(width-right,y(price)); ctx.stroke();
    annotations.push({price,value:level.price,label:`${level.kind === "extension" ? "拓展" : "回撤"} ${level.ratio}`,color:ctx.strokeStyle,fib:true});
  });
  if (fib?.anchors?.length) {
    const anchors = fib.anchors.map((a)=>({...a,index:points.findIndex((p)=>p.candle.ts_open === a.anchor_open_ms)})).filter((a)=>a.index >= 0);
    ctx.strokeStyle = "#98733e"; ctx.lineWidth = 1; ctx.setLineDash([3,3]); ctx.beginPath();
    anchors.forEach((a,i)=>i ? ctx.lineTo(x(a.index),y(Number(a.price))) : ctx.moveTo(x(a.index),y(Number(a.price)))); ctx.stroke(); ctx.setLineDash([]);
    fib.anchors.forEach((a,i)=>{ const index = points.findIndex((p)=>p.candle.ts_open === a.anchor_open_ms); if (index < 0) return;
      ctx.fillStyle = "#98733e"; ctx.beginPath(); ctx.arc(x(index),y(Number(a.price)),3,0,Math.PI*2); ctx.fill();
      ctx.fillText("ABC"[i],x(index)+5,y(Number(a.price))-6);
    });
  }
  ctx.setLineDash([5, 4]);
  levels.forEach((level) => {
    const price = Number(level.price); if (price < min || price > max) return;
    ctx.strokeStyle = level.role === "support" ? "#3e6f9f" : "#a34f5f";
    ctx.beginPath(); ctx.moveTo(left, y(price)); ctx.lineTo(width - right, y(price)); ctx.stroke();
    annotations.push({price,value:level.price,label:level.role === "support" ? "支撑" : "阻力",color:ctx.strokeStyle});
  });
  const lastClose = Number(points.at(-1).candle.close);
  annotations.push({price:lastClose,value:points.at(-1).candle.close,label:"收盘",color:ink});
  ctx.restore(); ctx.setLineDash([]);
  const labels = layoutPriceLabels(annotations, y, top + 12, bottom - 4, width < 700 ? 14 : 18);
  labels.forEach((a)=>{
    const py = a.sourceY, target = a.y;
    ctx.strokeStyle = a.color; ctx.lineWidth = .5;
    ctx.beginPath(); ctx.moveTo(width-right,py); ctx.lineTo(width-right+5,target-4); ctx.stroke();
    ctx.fillStyle = a.color; ctx.font = `${width < 700 ? 10 : 12}px 'Segoe UI',sans-serif`;
    const label = width < 700 ? a.label.replace("回撤 ","R ").replace("拓展 ","E ") : a.label;
    const labelX = width-right+8;
    ctx.fillText(label,labelX,target);
    ctx.fillStyle = a.fib ? priceInk : a.color;
    ctx.fillText(chartNumber(a.value ?? a.price),labelX+ctx.measureText(label).width+6,target);
  });
  ctx.font = "12px 'Segoe UI',sans-serif";
  const volumeTop = bottom + 12, volumeBottom = height - 26;
  const activity = chartActivity(points, chart.series), volumes = activity.values;
  const validVolume = (v) => v !== null && Number.isFinite(v) && v >= 0;
  const maxVolume = Math.max(...volumes.filter(validVolume), 0);
  points.forEach((point, index) => {
    if (!validVolume(volumes[index])) return;
    const h = maxVolume ? volumes[index] / maxVolume * (volumeBottom - volumeTop) : 0;
    ctx.globalAlpha = .35; ctx.fillStyle = Number(point.candle.close) >= Number(point.candle.open) ? bull : bear;
    ctx.fillRect(x(index) - Math.max(1, step * .55) / 2, volumeBottom - h, Math.max(1, step * .55), h);
  });
  const volumeUnit = activity.unit;
  ctx.globalAlpha = 1; ctx.fillStyle = ink; ctx.fillText(activity.label, width - right + 8, volumeTop + 14);
  ctx.fillText(`(${volumeUnit})`, width - right + 8, volumeTop + 29);
  const ticks = width < 500 ? 3 : 6;
  for (let i = 0; i < ticks; i++) {
    const index = Math.round((points.length - 1) * i / (ticks - 1));
    const date = new Date(points[index].candle.ts_open).toISOString().slice(5, 10);
    ctx.fillText(date, Math.min(width - right - 32, Math.max(left, x(index) - 18)), height - 5);
  }
  const index = cursor == null ? points.length-1 : Math.max(0,Math.min(points.length-1,Math.round(cursor)));
  const selected = points[index], c = selected.candle;
  if (cursor != null) {
    ctx.strokeStyle = ink; ctx.globalAlpha = .5; ctx.setLineDash([3,3]);
    ctx.beginPath(); ctx.moveTo(x(index),top); ctx.lineTo(x(index),volumeBottom); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(left,y(Number(c.close))); ctx.lineTo(width-right,y(Number(c.close))); ctx.stroke();
    ctx.globalAlpha = 1; ctx.setLineDash([]);
  }
  const readout = canvas.closest(".research-price-detail")?.querySelector("#research-chart-readout");
  if (readout) updateReadout(readout, {
    clock: `${new Date(c.ts_open).toISOString().slice(0,16).replace("T"," ")} UTC`,
    open: chartNumber(c.open), high: chartNumber(c.high), low: chartNumber(c.low), close: chartNumber(c.close),
    activity: activity.shortLabel, volume: chartNumber(volumes[index] === null ? null : c[activity.field]), unit: volumeUnit,
  });
  const clipped = periods.filter((period) => emaValues([period]).some((v) => v < min || v > max));
  const note = canvas.closest(".research-price-detail")?.querySelector("#research-chart-scale-note");
  if (note) note.textContent = `${axis.mode === "log" ? "对数坐标（等距表示相同比例）" : "线性坐标（等距表示相同价差）"} · ${range === "price" ? "价格聚焦" : "全部指标"}${clipped.length ? ` · ${clipped.length} 条均线部分超出当前视野，可切换全部指标查看` : ""}${axis.fallback ? " · 含非正价格，已采用线性坐标" : ""}`;
  canvas.dataset.priceScale = axis.mode; canvas.dataset.chartRange = range;
  canvas.dataset.priceMin = String(min); canvas.dataset.priceMax = String(max);
  canvas.dataset.labelLayout = JSON.stringify(labels.map(({label,price,value,y,sourceY,color,fib}) => ({label,price,y,sourceY,color,priceText:chartNumber(value ?? price),priceColor:fib ? priceInk : color})));
  canvas.dataset.volumeBasis = activity.basis;
  canvas.dataset.volumeMetric = activity.field;
  canvas.dataset.volumeUnit = volumeUnit;
  canvas.dataset.chartPeriods = periods.join(",");
  canvas.dataset.fibLevels = String(fib?.levels?.length || 0);
  canvas.dataset.plotLeft = String(left); canvas.dataset.plotWidth = String(plotWidth);
  canvas.dataset.cursorIndex = String(index);
  canvas.dataset.snapshotId = chart.snapshot_id;
  canvas.dataset.inputHash = chart.input_hash;
}
