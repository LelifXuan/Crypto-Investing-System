/** Small reference charts. Geometry only; indicator formulas stay on the analysis page. */
import { escapeHtml } from "../../core/dom.js";
import { referenceChartSelection } from "./reference_evidence.js?v=workspace-daily-sma-20261121";

const W = 520, H = 168, PAD = 8, BOTTOM = H - PAD;
const finite = (value) => value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value));
const numeric = (value) => finite(value) ? Number(value) : null;
const json = (value) => JSON.stringify(value).replace(/</g, "\\u003c");
const date = (value) => String(value || "").slice(0, 16).replace("T", " ");
const display = (value) => {
  if (!finite(value)) return "—";
  return Number(value).toLocaleString("en-US", { maximumFractionDigits: Math.abs(Number(value)) < 1 ? 6 : 2 });
};

function windowModel(chart, limit = 80) {
  const times = (chart?.times || []).slice(-limit);
  return { ...chart, times, series: (chart?.series || []).map((item) => ({ ...item,
    // Keep warm-up and missing values as gaps, including genuine numeric zero.
    values: times.map((_, index) => numeric(item.values?.[chart.times.length - times.length + index])),
  })) };
}

function pathFor(values, x, y) {
  let open = false;
  return values.map((value, index) => {
    if (!finite(value)) { open = false; return ""; }
    const command = open ? "L" : "M";
    open = true;
    return `${command}${x(index).toFixed(2)},${y(value).toFixed(2)}`;
  }).join(" ");
}

function reading(model, index) {
  return `${date(model.times[index])} UTC · ${model.series.map((item) => `${item.label} ${display(item.values[index])}`).join(" · ")}`;
}

export function renderIndicatorChart(item) {
  const model = windowModel(item.chart);
  if (!model.times.length) return "";
  const values = model.series.flatMap((series) => series.values).filter(finite).map(Number);
  const hasValues = values.length > 0;
  values.push(...(model.thresholds || []));
  let lo = model.domain?.[0] ?? Math.min(...values), hi = model.domain?.[1] ?? Math.max(...values);
  if (!hasValues) return '<div class="tws-mini-empty">历史长度不足，等待指标形成</div>';
  if (!model.domain) {
    const padding = (hi - lo || Math.abs(hi) || 1) * 0.08;
    lo -= padding; hi += padding;
    if (model.floorZero) lo = 0;
  }
  const x = (index) => PAD + (index + 0.5) / model.times.length * (W - PAD * 2);
  const y = (value) => PAD + (1 - (value - lo) / (hi - lo)) * (H - PAD * 2);
  const barWidth = Math.max(1, (W - PAD * 2) / model.times.length * 0.7);
  const baseline = y(Math.max(lo, Math.min(hi, 0)));
  const guide = (model.thresholds || []).filter((value) => value >= lo && value <= hi).map((value) =>
    `<line class="tws-mini-guide" x1="${PAD}" x2="${W - PAD}" y1="${y(value)}" y2="${y(value)}"/>`,
  ).join("");
  const drawing = model.series.map((series) => series.type === "bar"
    ? series.values.map((value, index) => finite(value) ? `<rect class="tws-mini-bar tone-${series.tone === "direction" ? (value >= 0 ? "bull" : "bear") : escapeHtml(series.tone)}" x="${x(index) - barWidth / 2}" y="${Math.min(y(value), baseline)}" width="${barWidth}" height="${Math.max(0.7, Math.abs(y(value) - baseline))}"/>` : "").join("")
    : `<path class="tws-mini-line tone-${escapeHtml(series.tone)}" d="${pathFor(series.values, x, y)}"/>`,
  ).join("");
  const legend = model.series.map((series) => `<span class="tone-${escapeHtml(series.tone)}"><i></i>${escapeHtml(series.label)}</span>`).join("") +
    ((model.thresholds || []).filter((value) => value !== 0).length ? `<span>参考 ${model.thresholds.filter((value) => value !== 0).join(" / ")}</span>` : "");
  const key = escapeHtml(item.key);
  return `<figure class="tws-mini-chart" data-ws-mini-chart="${key}" tabindex="0" aria-label="${escapeHtml(item.title)}；左右方向键查看读数">
    <div class="tws-mini-legend">${legend}<span class="tws-mini-range">${escapeHtml(display(lo))} — ${escapeHtml(display(hi))}</span></div>
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${escapeHtml(item.title)}历史图">
      <defs><clipPath id="tws-mini-${key}"><rect x="${PAD}" y="${PAD}" width="${W - PAD * 2}" height="${H - PAD * 2}"/></clipPath></defs>
      <g clip-path="url(#tws-mini-${key})">${guide}${drawing}<line class="tws-mini-crosshair" data-ws-mini-crosshair hidden x1="0" x2="0" y1="${PAD}" y2="${BOTTOM}"/></g>
    </svg>
    <figcaption><span>${escapeHtml(date(model.times[0]).slice(0, 10))}</span><span>${escapeHtml(date(model.times.at(-1)).slice(0, 10))}</span></figcaption>
    <output data-ws-mini-readout>${escapeHtml(reading(model, model.times.length - 1))}</output>
    <script type="application/json" data-ws-mini-model>${json(model)}</script>
  </figure>`;
}

export function renderStructureChart(selection) {
  const source = referenceChartSelection(selection);
  const candles = (source.priceCandles || []).slice(-80);
  if (candles.length < 2) return "";
  const start = Date.parse(candles[0].ts_open), end = Date.parse(candles.at(-1).ts_open);
  const low = Math.min(...candles.map((row) => Number(row.low)));
  const high = Math.max(...candles.map((row) => Number(row.high)));
  if (![low, high, start, end].every(Number.isFinite)) return "";
  const width = 800, height = 340, gutter = PAD, plotWidth = width - gutter - PAD;
  const range = high - low || Math.abs(high) * 0.01 || 1;
  const lo = low - range * 0.06, hi = high + range * 0.06;
  const x = (stamp) => PAD + 4 + (stamp - start) / (end - start || 1) * (plotWidth - 8);
  const y = (price) => PAD + (1 - (price - lo) / (hi - lo)) * (height - PAD * 2);
  const candleWidth = Math.min(8, plotWidth / candles.length * 0.65);
  const candleMarkup = candles.map((row) => {
    const [o, h, l, c] = [row.open, row.high, row.low, row.close].map(Number);
    if (![o, h, l, c].every(Number.isFinite)) return "";
    const cx = x(Date.parse(row.ts_open));
    return `<g class="tws-reference-candle ${c >= o ? "is-up" : "is-down"}"><line x1="${cx}" x2="${cx}" y1="${y(h)}" y2="${y(l)}"/><rect x="${cx - candleWidth / 2}" y="${Math.min(y(o), y(c))}" width="${candleWidth}" height="${Math.max(0.7, Math.abs(y(o) - y(c)))}"/></g>`;
  }).join("");
  const geometry = (source.structureOverlays || []).map((overlay) => {
    const points = (overlay.points || []).map((point) => {
      const time = point.time ?? point.ts ?? point.ts_open ?? point.timestamp;
      const stamp = typeof time === "number" ? (time < 1e12 ? time * 1000 : time) : Date.parse(time);
      const price = numeric(point.price ?? point.value ?? point.close ?? point.level);
      return Number.isFinite(stamp) && price !== null ? `${x(stamp)},${y(price)}` : null;
    });
    if (points.length < 2 || points.some((point) => point === null)) return "";
    return overlay.kind === "region" ? `<polygon class="tws-pattern-region" points="${points.join(" ")}"/>`
      : `<polyline class="tws-pattern-${escapeHtml(overlay.kind)}" points="${points.join(" ")}" fill="none"/>`;
  }).join("");
  const levels = (source.priceReference?.levels || []).filter((level) => finite(level.price) && Number(level.price) >= lo && Number(level.price) <= hi);
  const levelMarkup = levels.map((level) => {
    const cy = y(Number(level.price));
    return `<line class="tws-mini-guide" x1="${PAD}" x2="${width - gutter}" y1="${cy}" y2="${cy}"/>`;
  }).join("");
  return `<figure class="tws-structure-chart" data-ws-structure-chart>
    <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img" aria-label="${escapeHtml(source.chartLabel || "K线；结构待更新")}">
      <defs><clipPath id="tws-evidence-structure-clip"><rect x="${PAD}" y="${PAD}" width="${plotWidth}" height="${height - PAD * 2}"/></clipPath></defs>
      <g clip-path="url(#tws-evidence-structure-clip)">${candleMarkup}${geometry}</g>${levelMarkup}
    </svg>
    <figcaption><span>${escapeHtml(date(candles[0].ts_open))} UTC</span><span>${escapeHtml(date(candles.at(-1).ts_open))} UTC</span></figcaption>
    ${levels.length ? `<div class="tws-structure-levels">${levels.map((level) => `<span>${escapeHtml(level.label)} <b>${escapeHtml(display(level.price))}</b></span>`).join("")}</div>` : ""}
  </figure>`;
}

/** One delegated controller; redraws/SPA teardown remove every listener. */
export function mountEvidenceCharts(root) {
  const entries = [...root.querySelectorAll("[data-ws-mini-chart]")].map((figure) => ({
    figure, model: JSON.parse(figure.querySelector("[data-ws-mini-model]").textContent), index: null,
  }));
  const show = (entry, index) => {
    entry.index = Math.max(0, Math.min(entry.model.times.length - 1, index));
    entry.figure.querySelector("[data-ws-mini-readout]").textContent = reading(entry.model, entry.index);
    const crosshair = entry.figure.querySelector("[data-ws-mini-crosshair]");
    const cx = PAD + (entry.index + 0.5) / entry.model.times.length * (W - PAD * 2);
    crosshair.setAttribute("x1", cx); crosshair.setAttribute("x2", cx); crosshair.removeAttribute("hidden");
  };
  const find = (target) => entries.find((entry) => entry.figure.contains(target));
  const onMove = (event) => {
    const entry = find(event.target);
    if (!entry) return;
    const svg = entry.figure.querySelector("svg"), bounds = svg.getBoundingClientRect();
    if (event.clientY < bounds.top || event.clientY > bounds.bottom) return;
    const fraction = ((event.clientX - bounds.left) / bounds.width * W - PAD) / (W - PAD * 2);
    show(entry, Math.floor(fraction * entry.model.times.length));
  };
  const onKey = (event) => {
    const entry = find(event.target);
    if (!entry || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const last = entry.model.times.length - 1;
    show(entry, event.key === "Home" ? 0 : event.key === "End" ? last : (entry.index ?? last) + (event.key === "ArrowLeft" ? -1 : 1));
  };
  root.addEventListener("pointermove", onMove);
  root.addEventListener("keydown", onKey);
  return { destroy() { root.removeEventListener("pointermove", onMove); root.removeEventListener("keydown", onKey); } };
}
