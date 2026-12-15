import { classicPatternCandidates, primaryStructure, reversalFrames, currentStructureView, shortClassicWindow, reversalMinimum } from "./structureReading.js";
import { flowReference } from "./flowReference.js";
import { mountAutomaticRead } from "../ui/automaticRead.js";
import {
  chartSkeleton,
  escapeHtml,
  formatDateTime,
  formatNumber,
  knowledgeTooltip,
  revealStagger,
  setRoot,
  statusChip,
} from "../core/dom.js";
import { api, invalidateCache } from "../core/api.js";
import { createTaskRereader, waitForPrecomputeTask } from "../core/precompute.js";
import { chartWindowReady, checkReferenceInstrument, persistReferenceSelection, referenceState, REFERENCE_TIMEFRAMES } from "./referenceInstruments.js";
import { mountDropdown } from "../ui/dropdown.js";
import { getSeriesColor, getPatternFill } from "../ui/charts.js";

import { layoutStructureLabels, measureStructureLabelGutter } from "./structureLabels.js";
import { renderDisclosureToggle, setDisclosureState } from "../ui/disclosure.js";

let appState;
const SYSTEMS = [
  { key: "all", label: "全部系统" },
  { key: "swing", label: "摆动结构" },
  { key: "classic", label: "经典图形" },
  { key: "profile", label: "成交量 / 市场轮廓" },
];

const VIEWPORT_LABELS = {
  focus: "聚焦形态",
  swing: "摆动结构",
  classic: "经典图形",
  context: "结构背景",
  snapshot: "完整快照",
};

const VIEWPORT_CONFIG = {
  "15m": { minBars: 80, maxBars: 240, defaultFocusBars: 160, contextBars: 300, snapshotBars: 480, minPadding: 24, rightPadding: 8 },
  "1h": { minBars: 100, maxBars: 300, defaultFocusBars: 180, contextBars: 360, snapshotBars: 720, minPadding: 24, rightPadding: 8 },
  "4h": { minBars: 80, maxBars: 240, defaultFocusBars: 140, contextBars: 300, snapshotBars: 520, minPadding: 20, rightPadding: 6 },
  "1d": { minBars: 50, maxBars: 160, defaultFocusBars: 90, contextBars: 180, snapshotBars: 260, minPadding: 15, rightPadding: 5 },
  "1w": { minBars: 40, maxBars: 156, defaultFocusBars: 80, contextBars: 156, snapshotBars: 260, minPadding: 10, rightPadding: 4 },
  "1M": { minBars: 40, maxBars: 156, defaultFocusBars: 80, contextBars: 156, snapshotBars: 260, minPadding: 10, rightPadding: 4 },
};

const state = {
  sidebarCollapsed: false,
  selectedSystem: "all",
  minConfidence: 0.5,
  confidenceFilter: "curated",
  priceMode: "candles",
  viewMode: "focus",
  requestToken: 0,
  chartTimeframe: null,
  bundle: null,
};


const BIAS_LABELS = {
  unavailable: "待确认",
  bullish: "偏多",
  weak_bullish: "弱偏多",
  bearish: "偏空",
  weak_bearish: "弱偏空",
  uncertain: "结构分歧 / 不确定",
  neutral: "中性",
  no_clear_structure: "无清晰结构",
};

// 2026-07-27: the right-side system cards (摆动结构 / 经典图形 /
// 成交量·市场轮廓) all show a '已确认' chip on the tile head. Tint
// that chip with the system's directional bias so users can read the
// verdict at a glance instead of having to compare the chip against
// the per-card "偏多 / 偏空" title. Other neutral states (no_clear /
// uncertain / missing) fall back to chip-neutral.
function chipToneForDirection(direction) {
  if (direction === "bullish" || direction === "weak_bullish") return "chip-bullish";
  if (direction === "bearish" || direction === "weak_bearish") return "chip-bearish";
  return "chip-neutral";
}

const STATUS_LABELS = {
  observed: "近似参考",
  unavailable: "数据不足",
  confirmed: "已识别",
  candidate: "候选",
  armed: "待确认",
  invalidated: "失效",
  expired: "过期",
  high: "高",
  medium: "中",
  low: "低",
};



const SYSTEM_LABELS = {
  swing: "摆动结构",
  classic: "经典图形",
  profile: "成交量 / 市场轮廓",
  fused: "综合判断",
};

// Canonical Monet-aligned palette — shared with analysis.js + btc_derivatives.js (semantic lock).
// "price" wears the same near-black close-line color across all pages so users find it instantly.
const CHART_SERIES = {
  price: { label: "收盘价", color: "rgba(44, 56, 73, 0.42)", dash: "", width: 2.15 },
  swing: { label: "确认摆动路径", color: "#2563eb", dash: "5 7", width: 1.65 },
  classic: { label: "经典图形", color: "#b8924a", dash: "10 6", width: 2.75 },
  profile: { label: "成交量 / 市场轮廓", color: "#9686b9", dash: "4 7", width: 2.75 },
  fused: { label: "综合判断", color: "#6a7587", dash: "6 5", width: 2.45 },
};

function labelFor(map, value, fallback = "-") {
  return map[value] || value || fallback;
}

function normalizeCandles(payload) {
  if (Array.isArray(payload)) return payload;
  if (Array.isArray(payload?.candles)) return payload.candles;
  return [];
}

function normalizeTextList(items) {
  return Array.isArray(items) ? items.filter(Boolean).map((item) => String(item)) : [];
}

function matchesSelectedSystem(system) {
  return state.selectedSystem === "all" || system === state.selectedSystem;
}

function renderShell() {
  const instrument = appState.instrument;
  return setRoot(`
    <section class="structure-page structure-page-compact">
      <section class="hero-card structure-toolbar-card" aria-label="形态结构筛选与数据状态">
        <div class="toolbar-grid">
          <label class="field">
            <span>${appState.group === "stock" ? "美股标的 · OKX 现货" : "交易品种"}</span>
            <button class="dropdown"
                    data-dropdown-id="structure-instrument"
                    data-dropdown-size="default"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${instrument ? `${instrument.code} · ${instrument.name}` : ""}</span>
              <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            </button>
          </label>
          <label class="field">
            <span>周期</span>
            <button class="dropdown"
                    data-dropdown-id="structure-timeframe"
                    data-dropdown-size="default"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${appState.selectedTimeframe || ""}</span>
              <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            </button>
          </label>
          <label class="field">
            <span>系统 ${knowledgeTooltip("Structure System Filter", "tone-neutral")}</span>
            <button class="dropdown"
                    data-dropdown-id="structure-system"
                    data-dropdown-size="default"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${(SYSTEMS.find(s => s.key === state.selectedSystem) || {}).label || ""}</span>
              <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            </button>
          </label>
          <label class="field">
            <span>形态筛选 ${knowledgeTooltip("Minimum Confidence Filter", "tone-neutral")}</span>
            <button class="dropdown"
                    data-dropdown-id="structure-confidence"
                    data-dropdown-size="default"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${state.confidenceFilter === "curated" ? "已筛选主形态" : Number(state.minConfidence || 0).toFixed(2) + "+"}</span>
              <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            </button>
          </label>
          <label class="field">
            <span>视图模式 ${knowledgeTooltip("Overlay View", "tone-neutral")}</span>
            <button class="dropdown"
                    data-dropdown-id="structure-viewmode"
                    data-dropdown-size="default"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${VIEWPORT_LABELS[state.viewMode] || VIEWPORT_LABELS.focus}</span>
              <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            </button>
          </label>
          <div class="field action">

          </div>
        </div>
      </section>

      <section class="structure-overview-grid${state.sidebarCollapsed ? " is-sidebar-collapsed" : ""}">
        <article class="card structure-main-card">
          <div class="structure-main-head">
            <div>
              <p class="eyebrow">形态叠加图</p>
              <h2>${escapeHtml(instrument?.code || appState.selectedInstrumentId)} · ${escapeHtml(appState.selectedTimeframe)}</h2>
            </div>
            <div class="structure-main-actions">
              ${appState.group === "stock" ? '<button type="button" class="secondary" data-equity-jump aria-controls="equity-flows" aria-expanded="false">原股资金</button>' : ""}
              <button type="button" class="secondary" data-flow-jump aria-controls="structure-order-flow">订单流研究</button>
              <div id="structure-chart-state" class="structure-chart-state" aria-live="polite"></div>
              ${renderDisclosureToggle({ id: "structure-sidebar-toggle", controls: "structure-summary-panel", expanded: !state.sidebarCollapsed, expandLabel: "展开结构解读", collapseLabel: "收起结构解读" })}
            </div>
          </div>
          <div id="structure-statusbar" class="structure-chart-status" aria-live="polite"></div>
          <div id="structure-search-notes" aria-live="polite"></div>
          <div id="structure-chart-panel" class="structure-chart-panel"></div>
        </article>

        <!-- 解耦批视觉修缮（2026-10-11）：右侧系统摘要卡在快照到达前渲染
             骨架占位，不再是一张纯空白卡片（§7.10 可用态构图）。 -->
        <article class="card structure-summary-card" id="structure-summary-panel" aria-label="结构解读" ${state.sidebarCollapsed ? "hidden" : ""} aria-busy="true">
          <div class="structure-summary-skeleton" aria-hidden="true">
            <span class="skeleton-line w-40"></span>
            <span class="skeleton-line w-80"></span>
            <div class="skeleton-grid">
              <span class="skeleton-line w-60"></span>
              <span class="skeleton-line w-60"></span>
              <span class="skeleton-line w-60"></span>
              <span class="skeleton-line w-60"></span>
            </div>
            <span class="skeleton-line w-70"></span>
          </div>
        </article>
      </section>
      ${appState.group === "stock" ? '<div id="equity-flows" hidden></div>' : ""}
      <div id="structure-order-flow"></div>
    </section>
  `);
}

function formatAxisPrice(value) {
  if (!Number.isFinite(value)) return "-";
  if (Math.abs(value) >= 1000) return formatNumber(value, 0);
  return formatStructurePrice(value);
}

function formatStructurePrice(raw) {
  const value=Number(raw), magnitude=Math.abs(value);
  if (!Number.isFinite(value)) return "-";
  if (magnitude>=1 || magnitude===0) return formatNumber(value,2);
  if (magnitude<1e-10) return value.toPrecision(5);
  return value.toLocaleString("en-US",{maximumFractionDigits:Math.min(16,4-Math.floor(Math.log10(magnitude)))});
}

function structureChartTime(value, includeYear = false) {
  if (value === null || value === undefined || value === "") return "-";
  const date = value instanceof Date ? value : new Date(value);
  if (!Number.isFinite(date.getTime())) return "-";
  const iso=date.toISOString();
  return `${iso.slice(includeYear ? 0 : 5,10)} ${iso.slice(11,16)}`;
}

function formatAxisTime(value, timeframe) {
  if (timeframe === "1h" || timeframe === "4h") {
    return structureChartTime(value);
  }
  const formatted = structureChartTime(value, timeframe === "1M");
  if (formatted === "-") return "";
  if (timeframe === "1M") return formatted.slice(0, 7);
  return formatted.slice(0, 5);
}

function buildChartScale(candles, width, height, minPrice, maxPrice, { compactAxis = false, labelsBelow = false, annotationWidth = 40 } = {}) {
  // 窄容器时压缩刻度边距,给绘图区留出空间;字号保持 CSS 像素不变。
  const margin = compactAxis
    ? { top: 52, right: 14, bottom: 50, left: 52 }
    : { top: 42, right: labelsBelow ? 48 : annotationWidth, bottom: 58, left: 78 };
  const plot = {
    x: margin.left,
    y: margin.top,
    width: width - margin.left - margin.right,
    height: height - margin.top - margin.bottom,
  };
  const rawRange = Math.max(maxPrice - minPrice, Math.abs(maxPrice) * 0.01, Number.MIN_VALUE);
  const paddedMin = minPrice - rawRange * 0.08;
  const paddedMax = maxPrice + rawRange * 0.08;
  const xForIndex = (index) => plot.x + (candles.length > 1 ? (index / (candles.length - 1)) * plot.width : plot.width / 2);
  const yForPrice = (price) => plot.y + plot.height - ((Number(price) - paddedMin) / (paddedMax - paddedMin)) * plot.height;
  return { margin, plot, minPrice: paddedMin, maxPrice: paddedMax, xForIndex, yForPrice };
}

function buildLinePath(points, scale) {
  if (!points.length) return "";
  let drawing = false;
  return points
    .map((point, index) => {
      const close = Number(point?.close);
      if (!Number.isFinite(close) || close <= 0) {
        drawing = false;
        return "";
      }
      const command = drawing ? "L" : "M";
      drawing = true;
      return `${command} ${scale.xForIndex(index).toFixed(2)} ${scale.yForPrice(close).toFixed(2)}`;
    })
    .filter(Boolean)
    .join(" ");
}

function buildCloseMarkup(candles, scale) {
  // SVG moveto alone has no visible stroke. A single published close has
  // a position but no slope, so show that point without inventing a segment.
  if (candles.length === 1) {
    const bar = candles[0], close = Number(bar.close);
    if (!Number.isFinite(close) || close <= 0) return "";
    const title = `${structureChartTime(bar.ts_open,true)} UTC · 收 ${bar.close}`;
    return `<circle data-structure-close-line cx="${scale.xForIndex(0).toFixed(2)}" cy="${scale.yForPrice(close).toFixed(2)}" r="4" fill="var(--ink)"><title>${escapeHtml(title)}</title></circle>`;
  }
  return `<path data-structure-close-line d="${buildLinePath(candles, scale)}" fill="none" stroke="${CHART_SERIES.price.color}" stroke-width="${CHART_SERIES.price.width}" stroke-linecap="round" stroke-linejoin="round"></path>`;
}

function buildCandleMarkup(candles, scale) {
  const css = getComputedStyle(document.documentElement);
  const bull = css.getPropertyValue("--bull").trim() || "#34745f";
  const bear = css.getPropertyValue("--bear").trim() || "#a34f5f";
  const spacing = candles.length > 1 ? scale.plot.width / (candles.length - 1) : 12;
  const bodyWidth = Math.max(1, Math.min(9, spacing * 0.62));
  return candles.map((bar,index)=>{
    const [open,high,low,close] = [bar.open,bar.high,bar.low,bar.close].map(Number);
    if (![open,high,low,close].every((v)=>Number.isFinite(v) && v>0)
      || high<Math.max(open,close,low) || low>Math.min(open,close)) return "";
    const x=scale.xForIndex(index), oy=scale.yForPrice(open), cy=scale.yForPrice(close);
    const color=close>open ? bull : close<open ? bear : CHART_SERIES.price.color;
    const title=`${structureChartTime(bar.ts_open,true)} UTC · 开 ${bar.open} · 高 ${bar.high} · 低 ${bar.low} · 收 ${bar.close}`;
    return `<g class="structure-candle"><title>${escapeHtml(title)}</title><line x1="${x.toFixed(2)}" x2="${x.toFixed(2)}" y1="${scale.yForPrice(high).toFixed(2)}" y2="${scale.yForPrice(low).toFixed(2)}" stroke="${color}" stroke-width="1" vector-effect="non-scaling-stroke"/><rect x="${(x-bodyWidth/2).toFixed(2)}" y="${Math.min(oy,cy).toFixed(2)}" width="${bodyWidth.toFixed(2)}" height="${Math.max(1,Math.abs(cy-oy)).toFixed(2)}" fill="${color}"/></g>`;
  }).join("");
}

function buildAxisMarkup(candles, scale, { compactAxis = false } = {}) {
  const yTickCount = compactAxis ? 3 : 5;
  const yTicks = Array.from({ length: yTickCount }, (_, index) => scale.minPrice + ((scale.maxPrice - scale.minPrice) * index) / Math.max(yTickCount - 1, 1));
  const xTickCount = Math.min(compactAxis ? 3 : 6, candles.length);
  const xTicks = Array.from({ length: xTickCount }, (_, index) => Math.round(((candles.length - 1) * index) / Math.max(xTickCount - 1, 1)));
  const yMarkup = yTicks
    .map((tick) => {
      const y = scale.yForPrice(tick);
      return `
        <line class="structure-svg-grid" x1="${scale.plot.x}" y1="${y.toFixed(2)}" x2="${(scale.plot.x + scale.plot.width).toFixed(2)}" y2="${y.toFixed(2)}"></line>
        <text class="structure-svg-axis" x="${scale.plot.x - 12}" y="${(y + 4).toFixed(2)}" text-anchor="end">${escapeHtml(formatAxisPrice(tick))}</text>
      `;
    })
    .join("");
  const xMarkup = xTicks
    .map((index) => {
      const x = scale.xForIndex(index);
      const label = formatAxisTime(candles[index]?.ts_open, state.chartTimeframe || appState.selectedTimeframe);
      return `
        <line class="structure-svg-grid vertical" x1="${x.toFixed(2)}" y1="${scale.plot.y}" x2="${x.toFixed(2)}" y2="${(scale.plot.y + scale.plot.height).toFixed(2)}"></line>
        <text class="structure-svg-axis" x="${x.toFixed(2)}" y="${(scale.plot.y + scale.plot.height + 32).toFixed(2)}" text-anchor="middle">${escapeHtml(label)}</text>
      `;
    })
    .join("");
  return `
    <rect class="structure-svg-bg" x="${scale.plot.x}" y="${scale.plot.y}" width="${scale.plot.width}" height="${scale.plot.height}" rx="16"></rect>
    ${yMarkup}
    ${xMarkup}
    <path class="structure-axis-line" d="M ${scale.plot.x} ${scale.plot.y} V ${scale.plot.y + scale.plot.height} H ${scale.plot.x + scale.plot.width}"></path>
  `;
}

function normalizeTs(value) {
  const ts = new Date(value).getTime();
  return Number.isFinite(ts) ? ts : null;
}

function getGeometryPoints(item) {
  if (Array.isArray(item.points_json)) return item.points_json;
  if (Array.isArray(item.points)) return item.points;
  if (Array.isArray(item.meta_json?.points)) return item.meta_json.points;
  return [];
}

function pointTime(point) {
  return normalizeTs(point?.ts ?? point?.timestamp ?? point?.ts_open ?? point?.time);
}

// Each normalized chart window owns its candle array. Reuse its time
// lookup for every overlay anchor, with no references to retired windows.
const candleTimes = new WeakMap();
function nearestCandleIndex(candles, tsValue, fallbackIndex = 0) {
  const target = normalizeTs(tsValue);
  if (target === null || !candles.length) return fallbackIndex;
  let lookup = candleTimes.get(candles);
  if (!lookup) {
    const exact = new Map();
    const times = candles.map((candle, index) => {
      const ts = normalizeTs(candle.ts_open);
      if (ts !== null && !exact.has(ts)) exact.set(ts, index);
      return ts;
    });
    lookup = { exact, times };
    candleTimes.set(candles, lookup);
  }
  if (lookup.exact.has(target)) return lookup.exact.get(target);
  // Preserve the first nearest candle on ties and tolerate missing times.
  let bestIndex = 0;
  let bestDistance = Number.POSITIVE_INFINITY;
  lookup.times.forEach((ts, index) => {
    if (ts === null) return;
    const distance = Math.abs(ts - target);
    if (distance < bestDistance) {
      bestDistance = distance;
      bestIndex = index;
    }
  });
  return bestIndex;
}

function pointPrice(point) {
  const value = Number(point?.price ?? point?.value ?? point?.close ?? point?.level);
  return Number.isFinite(value) ? value : null;
}

function isSwingPointInsideCandleRange(point, candle) {
  const price = pointPrice(point);
  if (price === null) return false;
  const high = Number(point?.candle_high ?? candle?.high);
  const low = Number(point?.candle_low ?? candle?.low);
  if (!Number.isFinite(high) || !Number.isFinite(low)) return true;
  const upper = Math.max(high, low);
  const lower = Math.min(high, low);
  const tolerance = Math.max(Math.abs(upper - lower) * 0.002, Math.abs(price) * 0.00001, Number.MIN_VALUE);
  return price >= lower - tolerance && price <= upper + tolerance;
}

function hasExplicitIndex(point) {
  return point && point.index !== undefined && point.index !== null && Number.isFinite(Number(point.index));
}

function firstVisibleTs(candles) {
  return candles.length ? normalizeTs(candles[0]?.ts_open) : null;
}

function localIndexForPoint(point, candles, offset, fallbackIndex = 0) {
  // Geometry indices belong to the detection window, which can be longer
  // than the returned candles (especially weekly snapshots). Timestamp is
  // the stable identity; subtracting the chart offset from that index is not.
  const timestamp = pointTime(point);
  if (timestamp !== null) return nearestCandleIndex(candles, timestamp, fallbackIndex);
  if (hasExplicitIndex(point)) {
    return Math.max(0, Number(point.index) - offset);
  }
  return fallbackIndex;
}

function visiblePointInViewport(point, candles, offset) {
  if (!candles.length) return false;
  const pointTs = pointTime(point);
  const startTs = firstVisibleTs(candles);
  if (pointTs !== null && startTs !== null) return pointTs >= startTs;
  return !hasExplicitIndex(point) || Number(point.index) >= offset;
}

function shouldExtendToLatest(item, role) {
  const meta = item.meta_json || item.meta || {};
  if (meta.extend_to_latest === false) return false;
  if (meta.extend_to_latest === true) return true;
  const levelRoles = new Set(["support", "resistance", "neckline", "profile_poc", "profile_vah", "profile_val"]);
  // 2026-07-25: swing skeleton (zigzag / backbone / live leg) must
  // ALWAYS extend to the latest candle. Without this the dashed blue
  // line stops at the last confirmed swing high/low and leaves a
  // multi-day gap between the path and the live price action — the
  // user reads that as 'swing detector broken'. V1.7.x dropped
  // swing extension by accident when narrowing the levelRoles set;
  // this restores it without re-introducing classic-pattern-path
  // extension (which we still want to stop at breakIndex).
  if (
    role === "swing_zigzag"
    || role === "swing_backbone"
    || role === "swing_live_leg"
    || item.kind === "swing_zigzag"
    || item.kind === "swing_backbone"
    || item.kind === "swing_live_leg"
  ) return true;
  // 2026-07-27: classic pattern region polygons (震荡区间 / 通道 /
  // 矩形 / 三角形 fill) must also extend to the latest candle. The
  // original polygon right edge is anchored to the pattern's
  // confirmation candle, so without this the colored box visibly
  // stops mid-chart and the user reads it as 'pattern detector
  // broken' on a still-active range.
  if (role === "pattern_region" || item.kind === "region") return true;
  return levelRoles.has(role) || levelRoles.has(item.kind);
}

function extendOverlayToLatestCandle(mapped, role, candles, scale, item, priceGuide) {
  // overlay extension to latest visible candle
  if (!mapped.length || !candles.length) return mapped;
  // v2 owns its observed endpoint, including the first closed breakout bar.
  // Do not clip/re-extend its model geometry using a different front-end rule.
  if (item.meta_json?.projection_owned_by_contract) return mapped;
  // V1.7.x: once the classic pattern is broken (上破 / 下破 / 失效),
  // stop extending the boundary lines past the break point. The shape
  // is meant to describe the structure that *was*, not project where it
  // would have continued. Geometry already on the right side of the
  // break candle is dropped so the broken pattern doesn't visually
  // swallow subsequent price action.
  const terminalState = priceGuide && ["breakout", "breakdown", "invalidated"].includes(priceGuide.state);
  const breakIndex = Number.isInteger(priceGuide?.break_index) ? priceGuide.break_index : null;
  const breakX = terminalState && Number.isInteger(breakIndex)
    ? scale.xForIndex(breakIndex)
    : null;
  if (breakX !== null && mapped.some((point) => point.x > breakX)) {
    const clipped = [];
    for (const point of mapped) {
      if (point.x <= breakX) {
        clipped.push(point);
        continue;
      }
      const previous = clipped[clipped.length - 1];
      if (previous && point.x > previous.x) {
        const ratio = (breakX - previous.x) / (point.x - previous.x);
        clipped.push({
          x: breakX,
          y: previous.y + (point.y - previous.y) * ratio,
        });
      }
      break;
    }
    if (clipped.length >= 2) return clipped;
  }
  if (!shouldExtendToLatest(item, role)) return mapped;
  const latestX = scale.xForIndex(candles.length - 1);
  // 2026-07-27: classic pattern region polygons (the colored 震荡区间
  // / 通道 / 矩形 / 三角形 fill) are anchored to the pattern's
  // confirmation candle. Move the two right-side corners forward to
  // the latest X so the box visually fills the right side of the
  // chart up to live price action. We keep the polygon's left side
  // untouched (the pattern's left boundary is what defines the
  // pattern) and only slide the right edge.
  if (role === "pattern_region" || item.kind === "region") {
    const rightEdgeXs = Math.max(...mapped.map((point) => point.x));
    if (rightEdgeXs < latestX) {
      return mapped.map((point) =>
        point.x >= rightEdgeXs - 0.01 ? { ...point, x: latestX } : point
      );
    }
    return mapped;
  }
  const extendableRoles = new Set([
    "support",
    "resistance",
    "neckline",
    "upper_boundary",
    "lower_boundary",
    "range_high",
    "range_low",
    "support_zone",
    "resistance_zone",
    "invalidation_line",
  ]);
  if (extendableRoles.has(role)) {
    const last = mapped[mapped.length - 1];
    if (last.x < latestX) return [...mapped, { x: latestX, y: last.y }];
  }
  // 2026-07-27: swing skeleton lines (zigzag / backbone / live leg) are
  // a sequence of confirmed swing highs and lows. The previous
  // trendline-slope extrapolation only adds ONE more point, so the
  // visual line still ends several candles before the right edge of
  // the chart. Anchor the last segment to the latest candle's high or
  // low so the user sees a live swing dot at the right edge of the
  // chart (matching the dashed line endpoint).
  if (
    role === "swing_zigzag"
    || role === "swing_backbone"
    || role === "swing_live_leg"
    || item.kind === "swing_zigzag"
    || item.kind === "swing_backbone"
    || item.kind === "swing_live_leg"
  ) {
    const last = mapped[mapped.length - 1];
    if (last.x < latestX) {
      const latestIdx = candles.length - 1;
      const liveCandle = candles[latestIdx] || {};
      const lastY = last.y;
      // Pick whichever extreme of the live candle is closer to the
      // previous swing dot: the swing line is supposed to alternate
      // high-low-high-low, and the live dot should keep that pattern.
      const highY = Number.isFinite(scale.yForPrice(liveCandle.high))
        ? scale.yForPrice(liveCandle.high)
        : null;
      const lowY = Number.isFinite(scale.yForPrice(liveCandle.low))
        ? scale.yForPrice(liveCandle.low)
        : null;
      let liveY = lastY;
      if (highY !== null && lowY !== null) {
        liveY = Math.abs(highY - lastY) < Math.abs(lowY - lastY) ? highY : lowY;
      } else if (highY !== null) {
        liveY = highY;
      } else if (lowY !== null) {
        liveY = lowY;
      }
      return [...mapped, { x: latestX, y: liveY }];
    }
  }
  if (mapped.length >= 2) {
    const prev = mapped[mapped.length - 2];
    const last = mapped[mapped.length - 1];
    if (last.x < latestX && Math.abs(last.x - prev.x) > 0.01) {
      // For trendline-style slopes, also stop at the break point: extend
      // the line from the last anchor up to breakX (or latestX), whichever
      // comes first. We re-derive the slope from the trailing two anchors
      // so the trendline ends exactly at the break point with consistent
      // angle rather than running straight through it.
      const targetX = breakX !== null && breakX < latestX ? breakX : latestX;
      const slope = (last.y - prev.y) / (last.x - prev.x);
      if (targetX <= last.x) return mapped;
      return [...mapped, { x: targetX, y: last.y + slope * (targetX - last.x) }];
    }
  }
  return mapped;
}

function viewportConfig() {
  return VIEWPORT_CONFIG[state.chartTimeframe || appState.selectedTimeframe] || VIEWPORT_CONFIG["1d"];
}

function calculateViewport(candles, geometry, backendViewport = null) {
  const config = viewportConfig();
  const fullBars = candles.length;
  if (!fullBars) {
    return { candles: [], offset: 0, visibleBars: 0, fullBars: 0, overlayBars: 0, coverage: 0, autoFocused: false };
  }
  const latestIndex = fullBars - 1;
  const latestTs = normalizeTs(candles[latestIndex]?.ts_open);
  const firstTs = normalizeTs(candles[0]?.ts_open);
  const visibleGeometry = (geometry || []).filter((item) => {
    if (item.visible === false) return false;
    const meta = item.meta_json || item.meta || {};
    if (meta.visible_by_default === false) return false;
    const role = meta.role || "";
    if (role === "classic_pattern_path" || role === "pattern_path") return false;
    return true;
  });
  const focusMode = VIEWPORT_LABELS[state.viewMode] ? state.viewMode : "focus";
  const viewportGeometry =
    focusMode === "classic"
      ? visibleGeometry.filter((item) => item.system === "classic")
      : focusMode === "swing"
        ? visibleGeometry.filter((item) => item.system === "swing")
        : visibleGeometry;
  const starts = (viewportGeometry.length ? viewportGeometry : visibleGeometry)
    .flatMap((item) => getGeometryPoints(item).map(pointTime))
    .filter((value) => value !== null && (!latestTs || value <= latestTs) && (!firstTs || value >= firstTs));
  const activeStartTs = backendViewport?.active_start_ts ?? (starts.length ? Math.min(...starts) : null);
  const activeStartIndex =
    activeStartTs === null
      ? null
      : candles.findIndex((item) => {
          const ts = normalizeTs(item.ts_open);
          return ts !== null && ts >= activeStartTs;
        });
  const overlayBars = activeStartIndex === null || activeStartIndex < 0 ? 0 : latestIndex - activeStartIndex + 1;
  const coverage = fullBars ? overlayBars / fullBars : 0;
  const mode = focusMode;
  let displayBars;
  if (mode === "snapshot") {
    displayBars = Math.min(fullBars, config.snapshotBars);
  } else if (mode === "context") {
    displayBars = Math.min(fullBars, config.contextBars);
  } else if (backendViewport?.display_bars) {
    displayBars = Math.min(fullBars, Number(backendViewport.display_bars));
  } else if (overlayBars > 0) {
    const leftPadding = Math.max(Math.round(overlayBars * 0.25), config.minPadding);
    displayBars = Math.min(fullBars, Math.max(config.minBars, Math.min(config.maxBars, overlayBars + leftPadding + config.rightPadding)));
  } else {
    displayBars = Math.min(fullBars, config.defaultFocusBars);
  }
  const startIndex = Math.max(0, latestIndex - displayBars + 1);
  return {
    candles: candles.slice(startIndex),
    offset: startIndex,
    visibleBars: fullBars - startIndex,
    fullBars,
    overlayBars,
    coverage,
    activeStartTs,
    autoFocused: mode === "focus" && coverage > 0 && coverage < 0.45,
  };
}

function clipContractGeometry(item, points, candles, offset) {
  const region=item.kind === "region" || item.meta_json?.role === "pattern_region";
  if (!points.length || !candles.length || region && points.length!==4 || !region && points.length<2) return [];
  const at=(a,b,index)=>{
    const ai=Number(a.index), bi=Number(b.index), av=pointPrice(a), bv=pointPrice(b);
    if (![ai,bi,av,bv].every(Number.isFinite) || bi<=ai) return null;
    return {...a,index:index-offset,global_index:index,ts:candles[index-offset]?.ts_open,
      time:candles[index-offset]?.ts_open,price:av+(bv-av)*(index-ai)/(bi-ai)};
  };
  const top=[points[0],region ? points[1] : points.at(-1)];
  const bottom=region ? [points[3],points[2]] : top;
  const left=Math.max(offset,Number(top[0].index),Number(bottom[0].index));
  const right=Math.min(offset+candles.length-1,Number(top[1].index),Number(bottom[1].index));
  if (!Number.isFinite(left) || !Number.isFinite(right) || right<=left) return [];
  const clipped=region ? [at(...top,left),at(...top,right),at(...bottom,right),at(...bottom,left)]
    : [at(...top,left),at(...top,right)];
  return clipped.every(Boolean) ? clipped : [];
}

function visibleGeometryForViewport(geometry, candles, offset) {
  return geometry
    .map((item) => {
      const points = getGeometryPoints(item);
      if (item.meta_json?.projection_owned_by_contract) {
        return {...item,points_json:clipContractGeometry(item,points,candles,offset)};
      }
      const filtered = points
        .filter((point, index) => {
          // Never clamp a confirmed swing outside the candle window onto
          // its last bar. Forward projection is handled separately below.
          if (item.system === "swing") {
            const timestamp = pointTime(point);
            if (timestamp !== null && timestamp > normalizeTs(candles.at(-1)?.ts_open)) return false;
            if (timestamp === null && hasExplicitIndex(point)
                && Number(point.index) >= offset + candles.length) return false;
          }
          return visiblePointInViewport(point, candles, offset);
        })
        .map((point, index) => {
          const localIndex = localIndexForPoint(point, candles, offset, index);
          const globalIndex = hasExplicitIndex(point) ? Number(point.index) : point?.global_index;
          return { ...point, index: localIndex, global_index: Number.isFinite(Number(globalIndex)) ? Number(globalIndex) : undefined };
        });
      return { ...item, points_json: filtered };
    })
    .filter((item) => getGeometryPoints(item).length > 0);
}

function legendAvailability(geometry) {
  const hasSystem = (system, minPoints = 1) =>
    geometry.some((item) => item.system === system && getGeometryPoints(item).filter((point) => pointPrice(point) !== null).length >= minPoints);
  return {
    price: true,
    swing: hasSystem("swing", 2),
    classic: hasSystem("classic", 2),
    profile: hasSystem("profile", 1),
  };
}

function buildLegendMarkup(availability, {compactAxis=false,priceMode="line"}={}) {
  const helpText = {
    price: priceMode === "candles" ? "K线展示每根已收盘K线的开盘、最高、最低和收盘；形态与摆动点可直接对照影线。" : "收盘价只连接每根 K 线的收盘价格，不代表该周期完整的最高价与最低价范围。",
    swing: "摆动高点取对应 K 线最高价，摆动低点取对应 K 线最低价，因此可能高于或低于同期收盘线；虚线只表示摆动顺序，不代表中间时点的实际价格。",
  };
  const helpX = { price: 88, swing: 142 };
  const items = Object.entries(CHART_SERIES)
    .filter(([key]) => key !== "fused" && availability[key]);
  return items.map(
    ([key, series], index) => `
      <g transform="translate(${compactAxis ? 12+(index%2)*135 : 78 + index * 168}, ${compactAxis ? 14+Math.floor(index/2)*18 : 22})" class="${helpText[key] ? "structure-legend-help" : ""}">
        ${helpText[key] ? `<title>${escapeHtml(helpText[key])}</title>` : ""}
        <line x1="0" y1="0" x2="28" y2="0" stroke="${series.color}" stroke-width="${series.width}" stroke-dasharray="${series.dash}"></line>
        ${key === "swing" ? `<circle cx="0" cy="0" r="3.5" fill="${series.color}" stroke="#fbfcfe" stroke-width="1.4"></circle><circle cx="28" cy="0" r="3.5" fill="${series.color}" stroke="#fbfcfe" stroke-width="1.4"></circle>` : ""}
        <text class="structure-svg-axis structure-axis-label" x="36" y="4">${escapeHtml(key === "price" && priceMode === "candles" ? "K线" : compactAxis ? ({price:"收盘线",swing:"摆动路径",classic:"形态边界",profile:"成交量轮廓"})[key] || series.label : series.label)}</text>
        ${helpText[key] && !compactAxis ? `<text class="structure-legend-help-icon" x="${helpX[key]}" y="4">ⓘ</text>` : ""}
      </g>
    `).join("");
}

function buildLayerToggleMarkup() {
  return `
    <div class="structure-legend-toggles">
      <span class="structure-price-mode" role="group" aria-label="价格显示">
        <button type="button" class="secondary" data-structure-price-mode="candles" aria-pressed="${state.priceMode === "candles"}">K线</button>
        <button type="button" class="secondary" data-structure-price-mode="line" aria-pressed="${state.priceMode === "line"}">收盘线</button>
      </span>
      <label class="legend-toggle" id="toggle-swing"><input type="checkbox" ${overlayLayerState.swing ? "checked" : ""} onchange="toggleOverlayLayer('swing')">摆动骨架</label>
      <label class="legend-toggle" id="toggle-fill"><input type="checkbox" ${overlayLayerState.fill ? "checked" : ""} onchange="toggleOverlayLayer('fill')">图形填充</label>
      <label class="legend-toggle" id="toggle-boundary"><input type="checkbox" ${overlayLayerState.boundary ? "checked" : ""} onchange="toggleOverlayLayer('boundary')">图形边界</label>
      <label class="legend-toggle" id="toggle-candidate"><input type="checkbox" ${overlayLayerState.candidate ? "checked" : ""} onchange="toggleOverlayLayer('candidate')">候选图形（淡化）</label>
    </div>
  `;
}

// V1.7.x: candidate classic patterns (双底 / 双顶 / 通道 等 "候选" 形态)
// are intentionally hidden by default — the user asked for "only draw
// the highest-confidence shapes". The toggle in the layer panel can
// still opt-in during exploration, but the steady-state chart should
// never carry the "观察中" or "候选双底关键线 / 观察中" annotations
// because those add visual noise without committing to a verdict.
const overlayLayerState = { swing: true, fill: true, boundary: true, candidate: true };
window.toggleOverlayLayer = function(layer) {
  overlayLayerState[layer] = !overlayLayerState[layer];
  if (state.bundle) {
    renderFromBundle(state.bundle);
  }
};


function classicPatternPoint(point) {
  return {
    index: Number(point?.index ?? 0),
    time: point?.time,
    ts: point?.time,
    price: Number(point?.price ?? 0),
    label: point?.label || "",
  };
}

function classicPatternTooltip(candidate) {
  const explanation = candidate?.explanation || {};
  if (explanation.tooltip) return explanation.tooltip;
  const levels = (explanation.key_levels || [])
    .slice(0, 4)
    .map((item) => `${item.label} ${formatNumber(item.value, 2)}`)
    .join("；");
  return [
    candidate?.display_name || candidate?.pattern_type || "经典形态",
    explanation.status_text || candidate?.status,
    explanation.direction_text || candidate?.direction_bias,
    `置信度 ${formatNumber(candidate?.confidence, 2)}`,
    levels,
  ].filter(Boolean).join("｜");
}

function latestClose(candles) {
  if (!candles.length) return null;
  const value = Number(candles[candles.length - 1]?.close);
  return Number.isFinite(value) ? value : null;
}

function finiteLevel(value) {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function patternSearchStartIndex(primary, candles) {
  const startTime = primary?.display_range?.start_time
    ?? primary?.region?.polygon_points?.[0]?.time;
  if (startTime !== null && startTime !== undefined && startTime !== "") {
    return nearestCandleIndex(candles, startTime, 0);
  }
  const startIndex = Number(primary?.display_range?.start_index);
  return Number.isInteger(startIndex)
    ? Math.max(0, Math.min(candles.length - 1, startIndex))
    : 0;
}

function patternConfirmationIndex(primary, candles) {
  const status = String(primary?.status || "");
  if (!["breakout_confirmed", "breakdown_confirmed"].includes(status)) return null;
  const regionPoints = primary?.region?.polygon_points;
  if (!Array.isArray(regionPoints) || !regionPoints.length) return null;
  const confirmationTimes = regionPoints
    .map((point) => point?.time ?? point?.ts)
    .filter((value) => value !== null && value !== undefined && value !== "")
    .sort((left, right) => (normalizeTs(left) ?? 0) - (normalizeTs(right) ?? 0));
  return confirmationTimes.length
    ? nearestCandleIndex(candles, confirmationTimes[confirmationTimes.length - 1], 0)
    : null;
}

function currentPriceGuide(snapshot, candles) {
  const close = latestClose(candles);
  const primary = classicPatternCandidates(snapshot?.classic_patterns).find((candidate)=>candidate.display_role === "primary");
  const textDecision = snapshot?.overall?.text_decision || {};
  const levels = primary?.levels || {};
  if (close === null || !primary || primary.renderable === false) {
    return {
      state: "price_only",
      label: "仅展示价格走势",
      close,
      message: appState.selectedTimeframe === "1M"
        ? "月线样本不足时，当前先展示价格走势；结构判断等待更多 K 线确认。"
        : "当前没有可用的经典形态边界，先观察价格与摆动结构。",
    };
  }

  // 2026-07-25: channel / rectangle / triangle / wedge all expose
  // `breakout_confirm` and `breakdown_confirm` levels, but the
  // semantic of those levels differs across pattern types. For
  // CHANNEL specifically, breakout_confirm IS the upper boundary
  // line — `close > upper boundary` does NOT mean 'broke out of the
  // channel', it just means 'sat at the top of the channel'. The
  // snapshot's overall.text_decision.resolved_state already encodes
  // whether the close actually triggered a confirmed breakout. We
  // trust the backend verdict here and only fall back to the raw
  // level check when the snapshot verdict is missing.
  const resolved = textDecision.resolved_state || null;

  const progress = primary.target_progress;
  if (progress) {
    const key = progress.invalidated_closed_at ? "invalidation" : progress.second_target_closed_at ? "take_profit_2"
      : progress.first_target_closed_at ? "take_profit_1"
      : primary.status === "breakdown_confirmed" ? "breakdown_confirm" : "breakout_confirm";
    return { state: "target_progress", label: primary.explanation.status_text, close,
      level: finiteLevel(levels[key]), message: primary.explanation.summary };
  }

  const breakout = finiteLevel(levels.breakout_confirm);
  const breakdown = finiteLevel(levels.breakdown_confirm);
  if (primary.pattern_type === "symmetrical_triangle" && primary.contraction) {
    // A provisional triangle uses only the published close-confirmation verdict.
    // A raw boundary comparison would skip the detector's confirmation buffer.
    const confirmed = primary.status === "breakout_confirmed" || primary.status === "breakdown_confirmed";
    if (confirmed) {
      const up = primary.status === "breakout_confirmed";
      return { state: up ? "breakout" : "breakdown", label: up ? "收盘上破" : "收盘下破",
        close, level: up ? breakout : breakdown, break_index: patternConfirmationIndex(primary, candles) };
    }
    return { state: primary.status === "invalidated" || primary.status === "expired" ? primary.status : "inside",
      label: primary.explanation?.status_text || "等待收盘突破", close, level: null };
  }
  const invalidation = finiteLevel(levels.invalidation);
  const upper = textDecision.boundary_valid
    ? finiteLevel(textDecision.upper_boundary)
    : finiteLevel(levels.resistance_line ?? levels.resistance ?? levels.upper_boundary ?? levels.breakout_confirm);
  const lower = textDecision.boundary_valid
    ? finiteLevel(textDecision.lower_boundary)
    : finiteLevel(levels.support_line ?? levels.support ?? levels.lower_boundary ?? levels.breakdown_confirm);
  const direction = primary.direction_bias || "neutral";
  const patternStartIndex = patternSearchStartIndex(primary, candles);
  const confirmedBreakIndex = patternConfirmationIndex(primary, candles);

  if (resolved === "no_actionable_pattern") {
    return { state: "price_only", label: "暂无明确形态边界", close, level: null, message: textDecision.message || "当前没有可验证的经典形态边界。" };
  }
  if (resolved === "pattern_expired") {
    return { state: "expired", label: "旧形态边界已过期", close, level: null, message: textDecision.message || "旧形态已经超出有效投影范围。" };
  }

  if (Number.isFinite(invalidation) && ((direction === "bullish" && close < invalidation) || (direction === "bearish" && close > invalidation))) {
    return {
      state: "invalidated",
      label: "经典图形失效",
      close,
      level: invalidation,
      break_index: firstCrossIndex(candles, invalidation, direction === "bullish" ? "below" : "above", patternStartIndex),
      message: "最新收盘价已经触发经典图形失效位，旧形态不再作为入场依据；综合结论仍会参考摆动结构与市场轮廓。",
    };
  }
  // Only treat `close > breakout_confirm` as a true breakout if the
  // backend agrees (resolved_state includes 'breakout') OR the
  // backend didn't pass a resolved_state (legacy snapshots).
  if (Number.isFinite(breakout) && close > breakout && (resolved === null || /breakout/i.test(resolved))) {
    return {
      state: "breakout",
      label: "经典图形上破",
      close,
      level: breakout,
      break_index: confirmedBreakIndex ?? firstCrossIndex(candles, breakout, "above", patternStartIndex),
      message: "最新收盘价站上经典图形突破确认位，后续重点观察回踩是否守住突破位。",
    };
  }
  if (Number.isFinite(breakdown) && close < breakdown && (resolved === null || /breakdown/i.test(resolved))) {
    return {
      state: "breakdown",
      label: "经典图形下破",
      close,
      level: breakdown,
      break_index: confirmedBreakIndex ?? firstCrossIndex(candles, breakdown, "below", patternStartIndex),
      message: "最新收盘价跌破经典图形下沿确认位，旧区间支撑已被破坏。",
    };
  }
  if (textDecision.boundary_valid && Number.isFinite(upper) && Number.isFinite(lower) && lower < upper && close <= upper && close >= lower) {
    return { state: "inside", label: "位于形态内部", close, level: null, message: "价格仍在形态区间内部，需等待收盘突破或跌破后再确认方向。" };
  }
  return { state: "retest", label: "回踩确认中", close, level: Number.isFinite(upper) ? upper : lower, message: "价格已离开主要形态区域，需观察是否回踩边界并重新获得确认。" };
}

/**
 * Find the most recent candle index where the close first crossed the given
 * boundary level in the specified direction ("above" or "below"). The
 * search starts when the detected pattern becomes active, so an unrelated
 * crossing earlier in the 220-bar viewport cannot prevent the overlay from
 * being clipped at the real pattern break.
 */
function firstCrossIndex(candles, level, direction, startIndex = 0) {
  if (!Array.isArray(candles) || !Number.isFinite(level)) return null;
  let prev = null;
  const start = Math.max(0, Math.min(candles.length - 1, Number(startIndex) || 0));
  for (let i = start; i < candles.length; i += 1) {
    const value = Number(candles[i]?.close);
    if (!Number.isFinite(value)) continue;
    if (prev === null) {
      prev = value;
      continue;
    }
    const crossed = direction === "above"
      ? prev <= level && value > level
      : prev >= level && value < level;
    if (crossed) return i;
    prev = value;
  }
  return candles.length ? candles.length - 1 : null;
}

function buildContractionGuide(primary, guide, closeText) {
  const contraction = primary?.contraction;
  if (primary?.pattern_type !== "symmetrical_triangle" || !contraction) return "";
  const ranges = (contraction.leg_ranges_pct || []).map(finiteLevel);
  const width = finiteLevel(contraction.width_ratio);
  const volume = {
    contracting: "波段均量缩减", not_contracting: "波段均量未充分收缩", unavailable: "同期成交量证据不足",
  }[contraction.volume_state] || "同期成交量证据不足";
  const levels = primary.target_progress?.confirmed_levels || primary.levels || {};
  const upper = finiteLevel(levels.breakout_confirm);
  const lower = finiteLevel(levels.breakdown_confirm);
  const stateLabel = primary.target_progress ? guide.label : ({
    breakout_confirmed: "已收盘上破", breakdown_confirmed: "已收盘下破",
    invalidated: "形态已失效", expired: "形态已到期",
  }[primary.status] || "等待收盘突破");
  const evidence = [
    ranges.length >= 2 && ranges.every((v) => v !== null && v >= 0)
      ? "逐段振幅 " + ranges.map((v) => formatNumber(v, 2) + "%").join("、") : "",
    width !== null && width >= 0 && width < 1 ? "末端宽度为初始的 " + formatNumber(width * 100, 1) + "%" : "",
    volume,
  ].filter(Boolean);
  const bounds = [
    closeText,
    upper !== null ? "上破确认位 " + formatStructurePrice(upper) : "",
    lower !== null ? "下破确认位 " + formatStructurePrice(lower) : "",
  ].filter(Boolean);
  return `<div class="structure-price-guide" data-contraction-guide><strong>${escapeHtml(primary.display_name)} · ${escapeHtml(stateLabel)}</strong><span>${escapeHtml(bounds.join(" ｜ "))}</span><p class="muted">${escapeHtml(evidence.join("；"))}</p></div>`;
}

function buildCurrentPriceGuideMarkup(guide, textDecision, classicPatterns, candles) {
  if (!guide) return "";
  const levelText = Number.isFinite(guide.level) ? `关键位 ${formatStructurePrice(guide.level)}` : "";
  const closeText = Number.isFinite(guide.close) ? `最新收盘 ${formatStructurePrice(guide.close)}` : "";
  const contraction = buildContractionGuide(classicPatterns?.primary, guide, closeText);
  if (contraction) return contraction;
  const decision = textDecision || {};
  const closeAsOf = Date.parse(candles?.at(-1)?.ts_open);
  const activeChannels = state.bundle?.cache_state === "fresh" && !state.bundle?.is_stale
    ? classicPatternCandidates(classicPatterns).filter((item) => {
      const lower = Number(item.levels?.support_line);
      const upper = Number(item.levels?.resistance_line);
      return item.context_visible === true && item.quality_gate?.renderable === true
        && Number.isFinite(closeAsOf) && Date.parse(item.level_as_of) === closeAsOf
        && Number.isFinite(lower) && Number.isFinite(upper)
        && lower <= guide.close && guide.close <= upper;
    }) : [];
  if (activeChannels.length) {
    const descending = activeChannels.every((item) => item.direction_bias === "bearish");
    const primary = classicPatterns?.primary;
    const triangleBreak = String(primary?.pattern_type || "").includes("triangle")
      && primary?.status === "breakdown_confirmed";
    const title = descending ? `${triangleBreak ? "三角形下破后，" : "价格"}仍在下降通道内` : "价格位于已识别通道内";
    const ranges = activeChannels.map((item) => `${item.channel_scale === "broad" ? "较长" : "近期"}通道 ${formatStructurePrice(item.levels.support_line)}–${formatStructurePrice(item.levels.resistance_line)}`);
    const headline = guide.state === "target_progress" ? `${guide.label} · ${title}` : title;
    return `<div class="structure-price-guide guide-${descending ? "bearish" : "neutral"}"><strong>${escapeHtml(headline)}</strong><span>${escapeHtml([closeText, levelText, ...ranges].filter(Boolean).join(" ｜ "))}</span></div>`;
  }
  if (guide.state === "target_progress") {
    return `<div class="structure-price-guide"><strong>${escapeHtml(guide.label)}</strong><span>${escapeHtml([closeText, levelText].filter(Boolean).join(" ｜ "))}</span></div>`;
  }
  const boundaryText = decision.boundary_valid
    && Number.isFinite(Number(decision.lower_boundary))
    && Number.isFinite(Number(decision.upper_boundary))
    ? `${decision.pattern_label || "形态边界"} ${formatStructurePrice(decision.lower_boundary)}–${formatStructurePrice(decision.upper_boundary)}`
    : "";
  const headline = decision.headline || guide.label || "当前价格位置";
  const quiet = guide.state === "price_only";
  const nextTrigger = quiet ? "" : decision.next_trigger || "";
  const tone = decision.tone || guide.state || "neutral";
  return `
    <div class="structure-price-guide${quiet ? " is-quiet" : ""} guide-${escapeHtml(tone)}">
      <strong>${escapeHtml(headline)}</strong>
      <span>${escapeHtml([closeText, boundaryText, levelText].filter(Boolean).join(" ｜ "))}</span>
      ${nextTrigger ? `<p class="muted">下一触发：${escapeHtml(nextTrigger)}</p>` : ""}
    </div>
  `;
}

function suppressBrokenClassicOverlay(guide) {
  return false;
}

function suppressInvalidatedChannelOverlay(item) {
  const meta = item.meta_json || item.meta || {};
  const patternType = meta.pattern_type || item.pattern_type || item.structure_type;
  if (patternType !== "channel") return false;
  // A triangle break does not invalidate a separate channel. Each channel's
  // own published status and quality gate control its lifetime.
  return ["invalidated", "expired"].includes(item.status);
}

function buildGuideMarkerMarkup(guide, scale) {
  if (!Number.isFinite(guide?.level)) return "";
  const y = scale.yForPrice(guide.level);
  if (!Number.isFinite(y)) return "";
  const color = guide.state === "breakout" ? "#0f8f7d" : "#c66622";
  return `
    <line x1="${scale.plot.x}" y1="${y.toFixed(2)}" x2="${(scale.plot.x + scale.plot.width).toFixed(2)}" y2="${y.toFixed(2)}" stroke="${color}" stroke-width="2" stroke-dasharray="7 5" opacity="0.82"></line>
    <text data-structure-annotation="guide" data-anchor-y="${y}" class="structure-svg-axis structure-guide-label" x="${(scale.plot.x + scale.plot.width - 6).toFixed(2)}" y="${(y - 14).toFixed(2)}" text-anchor="end">${escapeHtml(guide.label || "关键位")} ${escapeHtml(formatAxisPrice(guide.level))}</text>
  `;
}

function channelMidlineGeometry(lines, candidate) {
  if (candidate.pattern_type !== "channel") return null;
  const upper = lines.find((line) => line.meta_json.role === "upper_boundary");
  const lower = lines.find((line) => line.meta_json.role === "lower_boundary");
  if (!upper || !lower || upper.points_json.length < 2
    || upper.points_json.length !== lower.points_json.length) return null;
  const points = upper.points_json.map((point, index) => {
    const other = lower.points_json[index];
    const upperTime = pointTime(point), lowerTime = pointTime(other);
    const sameAnchor = upperTime !== null || lowerTime !== null
      ? upperTime !== null && upperTime === lowerTime
      : hasExplicitIndex(point) && hasExplicitIndex(other) && point.index === other.index;
    const high = pointPrice(point), low = pointPrice(other);
    if (!sameAnchor || high === null || low === null || low <= 0 || high <= low) return null;
    // Price-space midpoint, before linear/log viewport projection. This is
    // display geometry from the same published bounds, never a new price fact.
    return { ...point, price: low + (high - low) / 2 };
  });
  if (points.some((point) => point === null)) return null;
  const scaleName = candidate.channel_scale === "broad" ? "较长"
    : candidate.channel_scale === "local" ? "近期" : "";
  const label = `${scaleName}通道中轴`;
  return {
    ...upper,
    kind: "channel_midline",
    points_json: points,
    labels_json: [label],
    meta_json: { ...upper.meta_json, role: "channel_midline", midline_label: label,
      tooltip: `${label} ${formatStructurePrice(points.at(-1).price)}` },
  };
}

function classicPatternsToGeometry(classicPatterns) {
  return classicPatternCandidates(classicPatterns).filter((candidate) => candidate?.renderable !== false
    && !candidate.target_progress?.invalidated_closed_at).flatMap((candidate) => {
    const role = candidate.display_role || "candidate";
    const region = candidate.region || {};
    const fillToken = region.fill_token || "patternNeutral";
    const tooltip = classicPatternTooltip(candidate);
    const contractOwned = classicPatterns.version === "classic-pattern-region-v2";
    const curatedPrimary = role === "primary" && candidate.renderable === true;
    const contextVisible = candidate.pattern_type === "channel" && candidate.context_visible === true
      && candidate.quality_gate?.renderable === true;
    const contextLabel = `${candidate.channel_scale === "broad" ? "较长" : "近期"}${candidate.display_name || "价格通道"}`;
    const regionGeometry = {
      system: "classic",
      kind: "region",
      status: candidate.status,
      visible: true,
      points_json: (region.polygon_points || []).map(classicPatternPoint),
      labels_json: [candidate.display_name || candidate.pattern_type],
      meta_json: {
        role: "pattern_region",
        display_role: role,
        pattern_type: candidate.pattern_type,
        confidence: candidate.confidence,
        fill_token: fillToken,
        fill_alpha: region.fill_alpha,
        boundary_alpha: region.boundary_alpha,
        tooltip,
        curated_primary: curatedPrimary,
        curated_context: contextVisible,
        channel_scale: candidate.channel_scale,
        context_label: contextVisible ? contextLabel : null,
        projection_owned_by_contract: contractOwned,
        pattern_label: [candidate.display_name, candidate.explanation?.status_text].filter(Boolean).join(" · "),
        visible_by_default: role === "primary",
      },
    };
    const lineGeometry = (candidate.lines || []).map((line) => ({
      system: "classic",
      kind: line.role || "boundary",
      status: candidate.status,
      visible: true,
      points_json: (line.points || []).map(classicPatternPoint),
      labels_json: [line.label || line.role || "边界"],
      meta_json: {
        role: line.role,
        display_role: role,
        pattern_type: candidate.pattern_type,
        confidence: line.confidence ?? candidate.confidence,
        tooltip,
        curated_primary: curatedPrimary,
        curated_context: contextVisible,
        channel_scale: candidate.channel_scale,
        context_label: contextVisible ? contextLabel : null,
        projection_owned_by_contract: contractOwned,
        visible_by_default: role === "primary",
        extend_to_latest: false,
      },
    }));
    const midline = channelMidlineGeometry(lineGeometry, candidate);
    if (midline) lineGeometry.push(midline);
    // Context channels keep their boundaries without stacking more fills over
    // the active triangle. Both still obey the existing boundary/candidate toggles.
    return contextVisible ? lineGeometry : [regionGeometry, ...lineGeometry];
  });
}

function buildOverlayMarkup(geometry, candles, scale, priceGuide) {
  return geometry
    .slice()
    .sort((left, right) => {
      const leftRole = (left.meta_json || {}).role || "";
      const rightRole = (right.meta_json || {}).role || "";
      const layer = (item, role) => {
        if (item.kind === "region" || role === "pattern_region") return 0;
        if (item.system === "classic") return 1;
        if (item.system === "swing") return 2;
        return 3;
      };
      return layer(left, leftRole) - layer(right, rightRole);
    })
    .map((item) => {
      if (item.system === "profile") return "";
      const meta = item.meta_json || {};
      const role = meta.role || "";

      if (item.system === "classic" && (item.kind === "pattern_path" || role === "classic_pattern_path")) {
        return "";
      }

      const isRegion = item.kind === "region" || role === "pattern_region";
      const isClassicBoundary = role === "upper_boundary" || role === "lower_boundary" || role === "channel_midline" || role === "neckline" || role === "resistance" || role === "support";
      const isSwing = role === "swing_backbone" || role === "swing_zigzag" || item.kind === "swing_zigzag";
      const isCandidate = (meta.display_role === "candidate" || role === "candidate");

      if (isRegion && !overlayLayerState.fill) return "";
      if (isSwing && !overlayLayerState.swing) return "";
      if (isClassicBoundary && !overlayLayerState.boundary) return "";
      if (isCandidate && !overlayLayerState.candidate) return "";

      let strokeColor = (CHART_SERIES[item.system] || CHART_SERIES.fused).color;
      let strokeWidth = 2.0;
      let strokeDash = "";
      let opacity = 1.0;

      if (role === "swing_backbone" || role === "swing_zigzag" || item.kind === "swing_zigzag") {
        opacity = 0.48;
        strokeWidth = CHART_SERIES.swing.width;
        strokeColor = getSeriesColor("swing");
        strokeDash = CHART_SERIES.swing.dash;
      } else if (role === "swing_live_leg" || item.kind === "swing_live_leg") {
        opacity = 0.36;
        strokeWidth = 1.5;
        strokeColor = getSeriesColor("swing_live_leg");
        strokeDash = "3 8";
      } else if (role === "neckline") {
        strokeColor = getSeriesColor("neckline");
        strokeWidth = 2.5;
        strokeDash = "6,3";
      } else if (role === "upper_boundary" || role === "resistance") {
        strokeColor = getSeriesColor("upper_boundary");
        strokeWidth = 2.2;
        strokeDash = "5,3";
      } else if (role === "lower_boundary" || role === "support") {
        strokeColor = getSeriesColor("lower_boundary");
        strokeWidth = 2.2;
        strokeDash = "5,3";
      } else       if (role === "pattern_zone" || item.kind === "zone") {
        opacity = 0.15;
        strokeColor = getSeriesColor("pattern_zone");
      }

      if (isCandidate) {
        opacity = Math.min(Number(meta.boundary_alpha ?? 0.35), 0.4);
        strokeWidth = Math.min(strokeWidth, 1.5);
        strokeDash = "7 6";
      }
      if (meta.curated_context) {
        strokeColor = meta.channel_scale === "broad" ? "#607f94" : "#806a9b";
        opacity = 0.72;
        strokeWidth = 1.6;
        strokeDash = meta.channel_scale === "broad" ? "10 5" : "3 5";
      }
      if (role === "channel_midline") {
        opacity = Math.min(opacity, 0.56);
        strokeWidth = 1.1;
        strokeDash = "8 4 2 4";
      }

      if (item.kind === "region" || role === "pattern_region") {
        const fillToken = meta.fill_token || "patternNeutral";
        const fillAlpha = Number(meta.fill_alpha ?? 0.12);
        const boundaryAlpha = Number(meta.boundary_alpha ?? 0.85);
        // 2026-08-27 §13.2 #4: pattern fills now derive from --pattern-fill-*
        // tokens via getPatternFill(tokenKey, alpha). fillToken labels from
        // upstream payload keep their legacy CamelCase strings; we map them
        // to CHART_SERIES keys for lookup.
        const fillTokenKeyMap = {
          patternBullish: "pattern_bullish_base",
          patternBearish: "pattern_bearish_base",
          patternNeutral: "pattern_neutral_base",
          patternMixed: "pattern_mixed_base",
        };
        const fillColor = getPatternFill(fillTokenKeyMap[fillToken] || "pattern_neutral_base", fillAlpha);
        const points = getGeometryPoints(item);
        const polyPoints = points
          .map((point) => {
            const explicitIndex = Number(point.index);
            const tsValue = point.ts ?? point.timestamp ?? point.ts_open ?? point.time ?? 0;
            const candleIndex = hasExplicitIndex(point)
              ? Math.max(0, Math.min(candles.length - 1, explicitIndex))
              : nearestCandleIndex(candles, tsValue, 0);
            const price = pointPrice(point);
            return { x: scale.xForIndex(candleIndex), y: price === null ? 0 : scale.yForPrice(price) };
          })
          .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y));
        if (polyPoints.length < 3) return "";
        // V1.7.x: clip the region's right edge to the break candle so the
        // pattern fill doesn't overlap candles that came after the
        // structure was invalidated / broken.
        const polyBreakX = !meta.projection_owned_by_contract && priceGuide && ["breakout", "breakdown", "invalidated"].includes(priceGuide.state)
          && Number.isInteger(priceGuide.break_index)
            ? scale.xForIndex(priceGuide.break_index)
            : null;
        const clippedPoly = polyBreakX !== null
          ? polyPoints.map((p) => (p.x > polyBreakX ? { x: polyBreakX, y: p.y } : p))
          : polyPoints;
        if (clippedPoly.length < 3) return "";
        const polyCoords = clippedPoly.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
        const title = meta.tooltip || meta.pattern_type || "";
        const labelAnchor = clippedPoly.slice().sort((a,b) => b.x - a.x || a.y - b.y)[0];
        const label = meta.display_role === "primary" && meta.pattern_label
          ? `<text data-structure-annotation="pattern" data-anchor-x="${labelAnchor.x}" data-anchor-y="${labelAnchor.y}" class="structure-pattern-label" x="${Math.max(scale.plot.x + 8, Math.min(...clippedPoly.map((p)=>p.x)) + 8).toFixed(1)}" y="${Math.max(scale.plot.y + 16, Math.min(...clippedPoly.map((p)=>p.y)) + 16).toFixed(1)}" fill="${strokeColor}" font-size="12" font-weight="600">${escapeHtml(meta.pattern_label)}</text>` : "";
        return `<polygon data-pattern-type="${escapeHtml(meta.pattern_type || "")}" data-pattern-role="${escapeHtml(meta.display_role || "")}" aria-label="${escapeHtml(meta.pattern_label || title)}" points="${polyCoords}" fill="${fillColor}" stroke="${strokeColor}" stroke-width="1.2" vector-effect="non-scaling-stroke" opacity="${boundaryAlpha}"${strokeDash ? ` stroke-dasharray="${strokeDash}"` : ""}><title>${escapeHtml(title)}</title></polygon>${label}`;
      }

      const points = getGeometryPoints(item);
      let mapped = points
        .map((point, index) => {
          const explicitIndex = Number(point.index);
          const tsValue = point.ts ?? point.timestamp ?? point.ts_open ?? point.time ?? index;
          const candleIndex = hasExplicitIndex(point)
            ? Math.max(0, Math.min(candles.length - 1, explicitIndex))
            : nearestCandleIndex(candles, tsValue, typeof tsValue === 'number' && tsValue < candles.length ? tsValue : index);
          if (isSwing && !isSwingPointInsideCandleRange(point, candles[candleIndex])) return null;
          const price = pointPrice(point);
          return { x: scale.xForIndex(candleIndex), y: price === null ? NaN : scale.yForPrice(price), point, candle: candles[candleIndex] };
        })
        .filter(Boolean)
        .filter((point) => Number.isFinite(point.x) && Number.isFinite(point.y));
      mapped = extendOverlayToLatestCandle(mapped, role, candles, scale, item, priceGuide);
      if (!mapped.length) return "";

      if (mapped.length === 1) {
        return `<circle cx="${mapped[0].x.toFixed(2)}" cy="${mapped[0].y.toFixed(2)}" r="5" fill="${strokeColor}" stroke="#fbfcfe" stroke-width="${strokeWidth}" opacity="${opacity}" />`;
      }

      const path = mapped
        .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x.toFixed(2)} ${point.y.toFixed(2)}`)
        .join(" ");
      const patternNames = {
        channel: "候选通道",
        double_top: "候选双顶",
        double_bottom: "候选双底",
      };
      const candidateName = patternNames[meta.pattern_type] || "候选形态";
      const titleText = meta.tooltip || (isCandidate ? `${candidateName}，尚未形成主形态确认。` : "");
      const title = titleText ? `<title>${escapeHtml(titleText)}</title>` : "";
      const isSwingGeometry = isSwing || role === "swing_live_leg" || item.kind === "swing_live_leg";
      const markers = isSwingGeometry
        ? mapped.map(({ x, y, point, candle }) => {
            const confirmed = point?.confirmed !== false;
            const kind = point?.label === "high" ? "摆动高点" : point?.label === "low" ? "摆动低点" : "最新收盘观察点";
            const time = point?.ts ?? candle?.ts_open ?? "-";
            const high = Number(point?.candle_high ?? candle?.high);
            const low = Number(point?.candle_low ?? candle?.low);
            const details = [
              `${state.chartTimeframe || appState.selectedTimeframe}｜${kind}`,
              `时间：${formatDateTime(time)}`,
              `价格：${formatNumber(pointPrice(point), 2)}`,
              Number.isFinite(high) ? `最高：${formatNumber(high, 2)}` : "",
              Number.isFinite(low) ? `最低：${formatNumber(low, 2)}` : "",
              `状态：${confirmed ? "已确认" : "观察中"}`,
            ].filter(Boolean).join("\n");
            return `<circle cx="${x.toFixed(2)}" cy="${y.toFixed(2)}" r="${confirmed ? 4.2 : 3.8}" fill="${confirmed ? strokeColor : "#fbfcfe"}" stroke="${strokeColor}" stroke-width="1.8" opacity="${confirmed ? 0.94 : 0.72}"><title>${escapeHtml(details)}</title></circle>`;
          }).join("")
        : "";
      // V1.7.x: drop the floating "观察中" annotation entirely. The
      // unconfirmed dot itself still renders (it's the latest live
      const observationLabel = "";
      const endPoint = mapped.at(-1);
      const candidateLabel = meta.curated_context && role === "upper_boundary" && endPoint
        ? `<text data-structure-annotation="channel" data-anchor-x="${endPoint.x}" data-anchor-y="${endPoint.y}" class="structure-pattern-label" x="${endPoint.x}" y="${endPoint.y}" fill="${strokeColor}" font-size="12" font-weight="600">${escapeHtml(meta.context_label)}</text>` : "";
      const midlineLabel = role === "channel_midline" && endPoint
        ? `<text data-structure-annotation="channel-midline" data-channel-scale="${escapeHtml(meta.channel_scale || "")}" data-anchor-x="${endPoint.x}" data-anchor-y="${endPoint.y}" class="structure-channel-midline-label" x="${endPoint.x}" y="${endPoint.y}" fill="${strokeColor}" font-size="11">${escapeHtml(meta.midline_label)} ${escapeHtml(formatStructurePrice(pointPrice(endPoint.point)))}</text>` : "";
      const shapeAttributes = item.system === "classic" ? ` data-pattern-boundary="${escapeHtml(role)}" data-pattern-type="${escapeHtml(meta.pattern_type || "")}" data-pattern-role="${escapeHtml(meta.display_role || "")}" data-channel-scale="${escapeHtml(meta.channel_scale || "")}"` : "";
      return `<path${shapeAttributes} d="${path}" fill="none" stroke="${strokeColor}" stroke-width="${strokeWidth}" vector-effect="non-scaling-stroke" opacity="${opacity}"${strokeDash ? ` stroke-dasharray="${strokeDash}"` : ""} stroke-linecap="round" stroke-linejoin="round">${title}</path>${markers}${observationLabel}${candidateLabel}${midlineLabel}`;
    })
    .join("");
}

function buildMarketProfileMarkup(geometry, scale, priceGuide) {
  const profile = geometry.filter((item) => item.system === "profile");
  const levels = [];
  profile.forEach((item) => {
    getGeometryPoints(item).forEach((point) => {
      const price = pointPrice(point);
      if (price !== null) levels.push({ price, label: point.label || point.kind || item.structure_type || "profile" });
    });
  });
  const uniqueLevels = [...new Map(levels.map((item) => [`${item.label}:${item.price}`, item])).values()].slice(0, 8);
  if (!uniqueLevels.length) return "";
  return uniqueLevels
    .map((item) => {
      const y = scale.yForPrice(item.price);
      if (!Number.isFinite(y) || y < scale.plot.y || y > scale.plot.y + scale.plot.height) return "";
      const label = String(item.label).toUpperCase().includes("VAH")
        ? "VAH"
        : String(item.label).toUpperCase().includes("VAL")
          ? "VAL"
          : String(item.label).toUpperCase().includes("POC")
            ? "POC"
            : "Profile";
      const opacity = label === "POC" ? 0.85 : 0.5;
      return `
        <line x1="${scale.plot.x}" y1="${y.toFixed(2)}" x2="${(scale.plot.x + scale.plot.width).toFixed(2)}" y2="${y.toFixed(2)}" stroke="${CHART_SERIES.profile.color}" stroke-width="${label === "POC" ? 2.4 : 1.6}" stroke-dasharray="8 7" opacity="${opacity}"></line>
		        <text data-structure-annotation="profile" data-anchor-y="${y}" class="structure-svg-axis structure-profile-label" x="${(scale.plot.x + scale.plot.width - 6).toFixed(2)}" y="${(y - 6).toFixed(2)}" text-anchor="end">${escapeHtml(label)} ${escapeHtml(formatAxisPrice(item.price))}</text>
      `;
    })
    .join("");
}

function displayStructureTerminology(markup) {
  // Presentation alias also covers previously published snapshots. Keep their
  // payloads, detector IDs and archived reasoning unchanged.
  return markup.replaceAll("对称三角形", "收敛三角形");
}

function bandLabel(row) {
  const labels = { left_higher: "左峰较高", right_higher: "右峰较高", left_lower: "左底较低", right_lower: "右底较低" };
  return labels[row.variant] || (row.pattern_type === "double_top" ? "近等高" : "近等低");
}

function cashReplayLinks(row) {
  if (appState.group !== "stock" || row.instrument_id !== appState.selectedInstrumentId) return "";
  const top = row.pattern_type === "double_top";
  const events = [[row.confirmation_time, top ? "首次跌破" : "首次突破"], [row.retest_time, "首次回到带内"],
    [row.reclaim_time, top ? "收复上沿" : "跌回下沿下方"]];
  return events.filter(([at]) => at && Number.isFinite(Date.parse(at))).map(([at, label]) => {
    const context = escapeHtml([row.timeframe, reversalName(row), label].join(" · "));
    return `<button type="button" class="secondary" data-flow-cutoff="${escapeHtml(at)}"
      data-flow-stock="${escapeHtml(row.instrument_id)}" data-flow-context="${context}"
      title="${context} · ${escapeHtml(structureChartTime(at,true))} UTC">${label}时资金</button>`;
  }).join(" ");
}

function describeBand(row) {
  const outer = row.neckline_band;
  if (!outer) return "";
  const range = (b) => [b.low, b.high].map(v => escapeHtml(formatStructurePrice(v))).join(" – ");
  const child = row.refinement;
  const role = { support: "支撑", resistance: "压力" };
  const evidence = [role[child?.left?.role], role[child?.right?.role]];
  const pair = evidence.every(Boolean) ? ` · 左侧${evidence[0]}与右侧${evidence[1]}` : "";
  const missing = {
    missing_flanking_swing: "缺少两侧摆动点", coincident_swings: "两侧摆动价相同",
    no_closed_bars: "同源历史不足", discontinuous_history: "同源历史不连续",
    zero_width_band: "外带已重合",
  }[child?.reason] || "行情或中心极值未通过核验";
  const fallback = child?.timeframe ? `${escapeHtml(child.timeframe)} ${missing}，保留外带`
    : row.timeframe === "1h" ? "1h 为最低观察周期，保留外带" : "暂不收窄";
  const label = child?.status === "refined"
    ? ` · ${escapeHtml(child.timeframe)} 内带 ${range(child)}${pair}${child.sensitive ? "（对取点窗口敏感）" : ""}`
    : ` · ${fallback}`;
  const volume = { higher:"放大", lower:"收缩", equal:"持平" }[row.volume_evidence?.second_vs_first];
  const top = row.pattern_type === "double_top";
  const phase = { confirmed:"收盘已穿越外带", retested:"收盘回到带内", reclaimed:top ? "收盘已收复上沿" : "收盘已跌回下沿之下",
    testing_second_extreme:"第二极值试探中", awaiting_neckline:"等待收盘穿越外带" }[row.stage];
  return `<div class="structure-reversal-reading" data-neckline-variant="${escapeHtml(row.variant)}">
    <strong>${reversalName(row)} · ${bandLabel(row)} · ${phase || "观察中"}</strong>
    <p>颈线外带 ${range(outer)}${label}</p>
    <p>两端 ${row.anchors.filter(a => a.role !== "neckline").map(a => escapeHtml(formatStructurePrice(a.price))).join(" / ")}${volume ? " · 第二处成交量较第一处" + volume : ""}</p>${cashReplayLinks(row)}</div>`;
}

function renderNecklineBands(patterns, candles, scale) {
  if (!candles.length || !matchesSelectedSystem("classic") || state.viewMode === "swing" || !overlayLayerState.fill) return "";
  return (patterns?.reversal_observations || []).map(row => {
    if (!row.confirmation_time && !overlayLayerState.candidate) return "";
    const anchor = normalizeTs(row.anchors?.[1]?.time);
    const index = candles.findIndex(c => normalizeTs(c.ts_open) >= anchor);
    if (index < 0 || !anchor) return "";
    const x = scale.xForIndex(index);
    const width = scale.xForIndex(candles.length - 1) - x;
    function rect(band, inner) {
      if (!band || !Number.isFinite(Number(band.low)) || !Number.isFinite(Number(band.high))) return "";
      const low = Math.max(scale.minPrice, Number(band.low));
      const high = Math.min(scale.maxPrice, Number(band.high));
      if (low > high) return "";
      const y = scale.yForPrice(high);
      return `<rect x="${x}" y="${y}" width="${width}" height="${Math.max(1,scale.yForPrice(low)-y)}" fill="${CHART_SERIES.classic.color}" fill-opacity="${inner ? .17 : .07}" stroke="${CHART_SERIES.classic.color}" stroke-opacity=".58" stroke-dasharray="${inner ? "none" : "5 4"}"/>`;
    }
    return `<g data-neckline-band="${escapeHtml(row.variant)}" pointer-events="none">${rect(row.neckline_band,false)}${row.refinement?.status === "refined" ? rect(row.refinement,true) : ""}</g>`;
  }).join("");
}

function renderReversalAnchors(patterns, candles, scale) {
  if (!patterns?.reversals?.length || !matchesSelectedSystem("classic") || state.viewMode === "swing") return "";
  const barIndices = new Map(candles.map((bar, i) => [normalizeTs(bar.ts_open), i]));
  return patterns.reversals.map((row) => {
    if (!["double_top", "double_bottom"].includes(row.pattern_type)) return "";
    const confirmed = row.stage === "confirmed";
    if (!confirmed && !overlayLayerState.candidate) return "";
    const color = CHART_SERIES.classic.color;
    const points = (row.anchors || []).map((anchor) => {
      const index = barIndices.get(normalizeTs(anchor.time)), price = Number(anchor.price);
      if (index == null || anchor.price == null || !Number.isFinite(price)) return null;
      return { x: scale.xForIndex(index), y: scale.yForPrice(price), role: anchor.role, price };
    });
    const segments = points.map((point, i) => point ? `${i && points[i-1] ? "L" : "M"} ${point.x} ${point.y}` : "").join(" ");
    const markers = points.filter(Boolean).map((point) => {
      const role = { first_extreme:"第一极值", neckline:"颈线", second_extreme:"第二极值" }[point.role] || "锚点";
      return `<circle cx="${point.x}" cy="${point.y}" r="3.5" fill="${color}"><title>${reversalName(row)} · ${role} ${escapeHtml(formatStructurePrice(point.price))}</title></circle>`;
    }).join("");
    return `<g data-reversal-anchors="${escapeHtml(row.pattern_type)}"><path d="${segments}" fill="none" stroke="${color}" stroke-width="2"${confirmed ? "" : ' stroke-dasharray="5 4"'} />${markers}</g>`;
  }).join("");
}

function chartDimensions(measureHost) {
  // 2026-09-04 (ui-audit P1#3): SVG 尺寸随容器实际宽度重算,不再固定
  // 1040×520 后整体缩小(390px 视口下 0.275 倍缩放,轴标签只剩 ~3.3px,
  // §7.9 图表可读性)。窄宽度下减少 x 轴标签数量并压缩左右边距,保持
  // 屏幕字号恒定。
  // Measure the inner content box (clientWidth includes padding; the SVG
  // lives inside it). When the panel still carries its loading text the
  // measurement falls back to the card, then to a sane desktop default.
  const hostCS = measureHost ? getComputedStyle(measureHost) : null;
  const innerWidth = measureHost && hostCS
    ? measureHost.clientWidth
      - (parseFloat(hostCS.paddingLeft) || 0)
      - (parseFloat(hostCS.paddingRight) || 0)
    : 0;
  const containerWidth = Math.max(
    280,
    Math.round(innerWidth || 1040),
  );
  const width = containerWidth;
  const height = Math.round(width < 640 ? Math.max(360, Math.min(480, width * 0.9))
    : Math.max(480, Math.min(800, window.innerHeight * 0.52, width * 0.55)));
  return { width, height };
}

function renderChart(snapshot, candles) {
  const chartPanel = document.getElementById("structure-chart-panel");
  const contractGeometry = classicPatternsToGeometry(snapshot.classic_patterns);
  // An empty screened contract means no drawable classic shape. Falling back
  // to raw detector geometry would resurrect candidates the server rejected.
  const rawGeometry = snapshot.classic_patterns
    ? (snapshot.geometry || []).filter((item) => item.system !== "classic").concat(contractGeometry)
    : (snapshot.geometry || []);
  const geometry = rawGeometry.filter((item) => {
    const confidence = Number(item.meta_json?.confidence ?? item.meta?.confidence ?? 1);
    const curated = state.confidenceFilter === "curated"
      && (item.meta_json?.curated_primary === true || item.meta_json?.curated_context === true);
    return matchesSelectedSystem(item.system) && (curated || confidence >= state.minConfidence);
  });
  const invalidSwingPointCount = rawGeometry
    .filter((item) => item.system === "swing")
    .reduce((total, item) => total + Number(item.meta_json?.invalid_point_count ?? item.meta?.invalid_point_count ?? 0), 0);

  if (!candles.length) {
    chartPanel.className = "structure-chart-panel empty";
    chartPanel.innerHTML = `<div class="empty-state">暂无可绘制的结构图。</div>`;
    return;
  }

  const backendViewport = snapshot.pattern_overlay?.viewport || snapshot.pattern_overlay?.pattern_overlay?.viewport || null;
  const viewport = calculateViewport(candles, geometry, backendViewport);
  const visibleCandles = viewport.candles.length ? viewport.candles : candles;
  const priceGuide = currentPriceGuide(snapshot, visibleCandles);
  // Count the full publication, not the zoomed or focused chart window.
  const short = shortClassicWindow(snapshot, candles);
  if (short) priceGuide.label = "经典图形待确认";
  const rawVisibleGeometry = visibleGeometryForViewport(geometry, visibleCandles, viewport.offset);
  const visibleGeometry = rawVisibleGeometry.filter((item) => {
    if (suppressInvalidatedChannelOverlay(item, priceGuide)) return false;
    if (!suppressBrokenClassicOverlay(priceGuide) || item.system !== "classic") return true;
    const role = item.meta_json?.role || "";
    return role !== "pattern_region" && role !== "upper_boundary" && role !== "lower_boundary";
  });
  const availability = legendAvailability(visibleGeometry);
  const candlePrices = visibleCandles
    .flatMap((item) => [Number(item.high ?? item.close), Number(item.low ?? item.close), Number(item.close)])
    .filter((value) => Number.isFinite(value) && value > 0);
  if (!candlePrices.length) {
    chartPanel.className = "structure-chart-panel empty";
    chartPanel.innerHTML = `<div class="empty-state">当前 K 线价格无效，暂时无法绘制结构图。</div>`;
    return;
  }
  const candleMin = Math.min(...candlePrices);
  const candleMax = Math.max(...candlePrices);
  const candleSpan = Math.max(candleMax - candleMin, Math.abs(candleMax) * 0.01, Number.MIN_VALUE);
  const overlayMin = candleMin - candleSpan * 0.5;
  const overlayMax = candleMax + candleSpan * 0.5;
  const overlayPrices = visibleGeometry
    .flatMap((item) => getGeometryPoints(item).map(pointPrice))
    .filter((value) => value !== null && value >= overlayMin && value <= overlayMax);
  const prices = [...candlePrices, ...overlayPrices];
  const minPrice = Math.min(...prices);
  const maxPrice = Math.max(...prices);
  const { width, height } = chartDimensions(chartPanel);
  const compactAxis = width < 640;
  // A collapsed reading rail gives its annotation lane back to the candles.
  // Keep the desktop ticks/font; only the labels move below the time axis.
  const labelsBelow = compactAxis || state.sidebarCollapsed;
  let scale = buildChartScale(visibleCandles, width, height, minPrice, maxPrice, { compactAxis, labelsBelow });
  const candleMarkup = state.priceMode === "candles" ? buildCandleMarkup(visibleCandles, scale) : "";
  const priceMode = candleMarkup ? "candles" : "line";
  const overlayMarkup = buildOverlayMarkup(visibleGeometry, visibleCandles, scale, priceGuide);
  const profileMarkup = buildMarketProfileMarkup(visibleGeometry, scale, priceGuide);
  const guideMarkerMarkup = buildGuideMarkerMarkup(priceGuide, scale);
  const coverageLabel = viewport.coverage ? `${(viewport.coverage * 100).toFixed(1)}%` : "-";

  chartPanel.className = "structure-chart-panel";
  chartPanel.dataset.snapshotVersion = snapshot.snapshot_version || "";
  chartPanel.innerHTML = displayStructureTerminology(`
    <svg viewBox="0 0 ${width} ${height}" data-price-mode="${priceMode}" class="structure-chart-svg${compactAxis ? " is-compact" : ""}" style="width: ${width}px; height: ${height}px;" role="img" aria-label="形态结构图">
      ${buildAxisMarkup(visibleCandles, scale, { compactAxis })}
      ${buildLegendMarkup(availability,{compactAxis,priceMode})}
      ${candleMarkup || buildCloseMarkup(visibleCandles, scale)}
      ${profileMarkup}
      ${overlayMarkup}
      ${renderNecklineBands(snapshot.classic_patterns, visibleCandles, scale)}
      ${renderReversalAnchors(snapshot.classic_patterns, visibleCandles, scale)}
      ${guideMarkerMarkup}
    </svg>
    ${invalidSwingPointCount > 0 ? `<div class="structure-geometry-warning" role="status">部分摆动点与 K 线无法对齐，已隐藏 ${invalidSwingPointCount} 个异常节点。</div>` : ""}
    ${buildCurrentPriceGuideMarkup(priceGuide, short ? null : snapshot.overall?.text_decision, snapshot.classic_patterns, visibleCandles)}
    <div class="structure-chart-footer">
      ${buildLayerToggleMarkup()}
      <div class="structure-chart-meta">
        <span>视图：${escapeHtml(VIEWPORT_LABELS[state.viewMode] || VIEWPORT_LABELS.focus)}</span>
        <span>可见 K 线：${visibleCandles.length}/${candles.length}</span>
        <span>末根开盘：${escapeHtml(structureChartTime(visibleCandles.at(-1)?.ts_open,true))} UTC</span>
        ${viewport.autoFocused ? `<span>自动聚焦：${coverageLabel}</span>` : ""}
      </div>
    </div>
  `);
  const svg = chartPanel.querySelector("svg");
  if (!labelsBelow) {
    const annotationWidth = measureStructureLabelGutter(svg);
    if (annotationWidth !== scale.margin.right) {
      scale = buildChartScale(visibleCandles, width, height, minPrice, maxPrice, { annotationWidth });
      svg.innerHTML = displayStructureTerminology(`${buildAxisMarkup(visibleCandles, scale, { compactAxis })}
        ${buildLegendMarkup(availability, { compactAxis, priceMode })}
        ${priceMode === "candles" ? buildCandleMarkup(visibleCandles, scale) : buildCloseMarkup(visibleCandles, scale)}
        ${buildMarketProfileMarkup(visibleGeometry, scale, priceGuide)}
        ${buildOverlayMarkup(visibleGeometry, visibleCandles, scale, priceGuide)}
        ${renderNecklineBands(snapshot.classic_patterns, visibleCandles, scale)}
      ${renderReversalAnchors(snapshot.classic_patterns, visibleCandles, scale)}
        ${buildGuideMarkerMarkup(priceGuide, scale)}`);
    }
  }
  svg.dataset.annotationGutter = String(scale.margin.right);
  layoutStructureLabels(svg, scale.plot, { compact: labelsBelow });
  chartPanel.querySelectorAll("[data-structure-price-mode]").forEach((button)=>{
    button.addEventListener("click",()=>{
      state.priceMode = button.dataset.structurePriceMode === "line" ? "line" : "candles";
      appState.write("structurePriceMode", state.priceMode);
      renderChart(snapshot,candles);
    });
  });
}

function renderSummary(snapshot, search, short) {
  const systems = Array.isArray(snapshot.systems) ? snapshot.systems : [];
  const panel = document.getElementById("structure-summary-panel");
  const orderedSystems = ["swing", "classic", "profile"].map((key) => systems.find((item) => item.system === key) || null);

  const mainShape = primaryStructure(snapshot);

  panel.setAttribute("aria-busy", "false");
  panel.innerHTML = displayStructureTerminology(`
    <div class="structure-summary-grid">
      <section class="structure-systems-evidence" aria-label="分组依据">
      <div class="structure-systems-list">${orderedSystems
        .map((system, index) => {
          if (index === 1 && short) {
            return `<article class="structure-summary-tile structure-system-merge">
              <div class="structure-system-merge-head">
                <div><p class="eyebrow">经典图形</p><strong class="structure-system-title">${escapeHtml(short.title)}</strong></div>
                ${statusChip(short.state)}
              </div>
              <ul class="plain-list compact"><li>${escapeHtml(short.reasons[0])}</li></ul>
            </article>`;
          }
          if (!system && index === 1 && search) {
            return `<article class="structure-summary-tile structure-system-merge">
              <p class="eyebrow">经典形态</p><strong>暂无有效形态</strong></article>`;
          }
          if (!system) {
            return `
              <article class="structure-summary-tile structure-system-merge">
                <div class="structure-system-merge-head">
                  <div>
                    <p class="eyebrow">系统结果</p>
                    <strong>待补齐</strong>
                  </div>
                  ${statusChip("快照补全中")}
                </div>
                <ul class="plain-list compact">
                  <li>该系统卡片暂未落入当前快照，页面会自动尝试补刷新。</li>
                </ul>
              </article>
            `;
          }
          // The screened main shape owns its visible explanation. The legacy
          // fusion score can contain other candidates and remains a backend fact.
          const chartClassic = system.system === "classic" && Boolean(snapshot.classic_patterns);
          const direction = chartClassic ? (mainShape?.status === "invalidated" ? "neutral" : mainShape?.direction_bias) : system.direction || system.bias;
          const title = chartClassic ? mainShape?.display_name || "暂无清晰形态" : labelFor(BIAS_LABELS, direction);
          const status = chartClassic
            ? mainShape?.explanation?.status_text || (mainShape ? "说明待补齐" : "未形成主图形态")
            : system.system === "swing" && system.status === "observed" ? "摆动观察" : labelFor(STATUS_LABELS, system.status || "confirmed");
          const reasons = normalizeTextList(chartClassic
            ? mainShape?.explanation?.evidence || (mainShape
              ? ["主图形态已识别，详细依据尚未收录。"]
              : ["当前没有通过筛选的主图形态，先观察价格与摆动结构。"])
            : system.top_reasons || system.drivers_json);
          const visibleReasons = chartClassic && mainShape?.target_progress ? reasons.slice(-2) : reasons.slice(0, 2);
          return `
            <article class="structure-summary-tile structure-system-merge">
              <div class="structure-system-merge-head">
                <div>
                  <p class="eyebrow">${escapeHtml(labelFor(SYSTEM_LABELS, system.system))}</p>
                  <strong class="structure-system-title">${escapeHtml(title)}</strong>
                </div>
                ${statusChip(status, chipToneForDirection(direction))}
              </div>
              <ul class="plain-list compact">
                ${(visibleReasons.length ? visibleReasons : ["暂无额外说明"]).map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
              </ul>
            </article>
          `;
        })
        .join("")}</div></section>
    </div>
  `);
}

function reversalName(row) {
  return row.pattern_type === "double_top" ? "M 顶" : "W 底";
}

function renderReversalFrames(bundle) {
  const frames = reversalFrames(bundle, { instrumentId: appState.selectedInstrumentId, timeframe: appState.selectedTimeframe }).filter(frame => !frame.stale);
  if (!frames.length) return "";
  function details(row) {
    const top = row.pattern_type === "double_top", levels = row.levels || {};
    const price = (key) => levels[key] == null ? "待核验" : formatStructurePrice(levels[key]);
    const confirmed = row.stage === "confirmed";
    const stage = confirmed ? "颈线已确认" : row.stage === "testing_second_extreme"
      ? (top ? "第二峰试探中" : "第二底试探中") : "等待颈线确认";
    const height = top ? "颈线减去峰颈高度" : "颈线加上底颈高度";
    return `<div class="structure-reversal-reading" data-stage="${escapeHtml(row.stage)}">
      <strong>${reversalName(row)} · ${stage}</strong>
      <p>${confirmed ? "已收盘" : "待收盘"}${top ? "跌破" : "突破"}颈线 ${escapeHtml(price("neckline"))} · 失效位 ${escapeHtml(price("invalidation"))}</p>
      <p>${confirmed ? "第一目标" : "确认后第一目标"} ${escapeHtml(price("take_profit_1"))}（${height} ${escapeHtml(price("pattern_height"))}）</p></div>`;
  }
  const [local, parent] = frames;
  function matchingBand(row, bands) {
    return bands.find(b => row.pattern_type === b.pattern_type && row.anchors?.length === 3 &&
      row.anchors.every((a, i) => a.time === b.anchors?.[i]?.time && a.price === b.anchors[i].price));
  }
  const w = local.rows.find((row) => row.pattern_type === "double_bottom");
  const paired = local.timeframe === "4h" && parent?.timeframe === "1d" && w && !local.stale && !parent.stale
    && !["pending", "unavailable", "insufficient_history"].includes(parent.status);
  let reading = "";
  if (paired && parent.rows.some((row) => row.pattern_type === "double_top" && row.stage === "confirmed")) {
    reading = "日线 M 顶已确认，4 小时 W 底对应反弹情景。后续续跌须等反弹失效或出现新的下破证据。";
  } else if (paired && !parent.rows.length) {
    const latest = [...parent.archived].sort((a, b) => Date.parse(b.ended_at) - Date.parse(a.ended_at))[0];
    const end = Date.parse(latest?.ended_at);
    // The daily history has its own retention window and can predate the visible 4h chart.
    const dailyCutoff = Date.parse(parent.asOf);
    const secondTest = Date.parse(w.anchors?.find((a) => a.role === "second_extreme")?.time);
    if (latest?.pattern_type === "double_top" && latest.status === "completed" && end <= dailyCutoff && end <= secondTest) {
      const phase = w.stage === "confirmed" ? "已确认，观察等距反弹目标" : w.stage === "awaiting_neckline"
        ? "正在等待收盘突破颈线" : "仍在试探第二底，等距目标须等收盘突破颈线";
      reading = `日线 M 顶已达目标。4 小时 W 底${phase}。若收盘跌破 W 底失效位或日线出现新的下破，再评估续跌情景。`;
    }
  }
  return `<section class="structure-reversal-frames" aria-label="多周期形态观察">${frames.map((f) => {
    const count = f === local ? bundle.candles?.length : bundle.higher_timeframe?.closed_bars;
    const minimum = reversalMinimum(f.timeframe);
    const status = {pending:"正在更新", unavailable:"数据暂不可用"}[f.status]
      || (minimum && count > 0 && count < minimum ? `M 顶与 W 底至少需要 ${minimum} 根已收盘 K 线` : "");
    const history = f.archived.map((row) => {
      const outcome = row.status === "invalidated" ? "已失效" : "已完成";
      const target = row.levels?.take_profit_1;
      return `<p class="structure-reversal-history">历史 · ${reversalName(row)} · ${outcome}${target == null ? "" : " · 当时第一目标 " + escapeHtml(formatStructurePrice(target))} · ${escapeHtml(String(row.ended_at).slice(0,16).replace("T"," "))} UTC</p>`;
    }).join("");
    const source = f === local ? bundle.snapshot : bundle.higher_timeframe?.snapshot;
    const observations = (f === local ? null : bundle.higher_timeframe?.reversal_observations)
      ?? source?.classic_patterns?.reversal_observations ?? [];
    const standard = f.rows.map(row => {
      const band = matchingBand(row, observations);
      if (!band) return details(row);
      const reached = ["reclaimed", "retested"].includes(band.stage);
      const target = row.levels?.take_profit_1;
      // A historical breakdown can already have been reclaimed. Show its
      // clock and the current band state together, without a new direction.
      const qualifier = reached ? "首次确认时第一目标" : row.confirmation_time ? "第一目标" : "确认后第一目标";
      const confirmed = row.confirmation_time ? ` · 首次确认 ${escapeHtml(structureChartTime(row.confirmation_time, true))} UTC` : "";
      const invalidation = row.levels?.invalidation;
      return describeBand(band) + `<p class="structure-copy">${target == null ? "" : qualifier + " " + escapeHtml(formatStructurePrice(target))}${invalidation == null ? "" : " · 失效位 " + escapeHtml(formatStructurePrice(invalidation))}${confirmed}</p>`;
    }).join("");
    const bands = observations.filter(b => !f.rows.some(row => matchingBand(row, [b]))).map(describeBand).join("");
    const context = f.pattern && !["double_top", "double_bottom"].includes(f.pattern.pattern_type) ? f.pattern.display_name : "";
    return `<article data-reversal-period="${escapeHtml(f.timeframe)}"><p class="eyebrow">${escapeHtml(f.period)}${context ? " · " + escapeHtml(context) : ""}</p>
      ${standard || (bands ? "" : `<p>${escapeHtml(status || (f.screened ? "暂无进行中的 M 顶或 W 底" : "反转形态待更新"))}</p>`)}${bands}${history}</article>`;
  }).join("")}${reading ? `<p class="structure-reversal-context">${escapeHtml(reading)}</p>` : ""}</section>`;
}

function renderFromBundle(bundle, { fromRead = false } = {}) {
  if (!bundle) {
    return;
  }
  const view = currentStructureView(bundle, { includeBands: true });
  // A larger-period reply can change just the notes. Keep the live SVG and
  // focused controls only when the actual plotted window is identical.
  // User changes to layers, filters and viewport always take the redraw path.
  const previous = state.bundle;
  let keepChart = false;
  if (fromRead && previous?.snapshot && previous.cache_state === bundle.cache_state
      && previous.is_stale === bundle.is_stale && document.querySelector("#structure-chart-panel .structure-chart-svg")) {
    const prior = currentStructureView(previous, { includeBands: true });
    keepChart = prior.expanded === view.expanded
      && JSON.stringify(prior.snapshot) === JSON.stringify(view.snapshot)
      && JSON.stringify(prior.candles) === JSON.stringify(view.candles);
  }
  state.chartTimeframe = view.expanded ? (view.snapshot.timeframe === "30d" ? "1M" : view.snapshot.timeframe) : null;
  updateChartTitle();
  state.bundle = bundle;
  const candles = normalizeCandles(view.candles);
  const snapshot = view.snapshot;
  document.getElementById("structure-search-notes").innerHTML = displayStructureTerminology(renderReversalFrames(bundle)) + [view.search, view.history]
    .filter(Boolean).map((line) => `<p class="structure-copy">${escapeHtml(line)}</p>`).join("");
  const safeSnapshot = {
    active_items: [],
    systems: [],
    geometry: [],
    diagnostics: {},
    overall: {},
    ...snapshot,
  };
  document.getElementById("structure-chart-panel").dataset.snapshotState = "ready";
  document.getElementById("structure-chart-panel").setAttribute("aria-busy", "false");
  if (!keepChart) renderChart(safeSnapshot, candles);
  // 2026-09-04 (P1#3): first render can measure the panel while it still
  // carries the loading-shell width. Once this frame lays out, re-render
  // once if the real inner width diverges from the rendered SVG width.
  requestAnimationFrame(() => {
    const panel = document.getElementById("structure-chart-panel");
    const svg = panel?.querySelector(".structure-chart-svg");
    if (!panel || !svg || state.bundle !== bundle) return;
    const cs = getComputedStyle(panel);
    const inner = panel.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0);
    const rendered = svg.viewBox.baseVal.width;
    if (inner >= 280 && Math.abs(inner - rendered) > 1) {
      renderChart(safeSnapshot, candles);
    }
  });
  renderSummary(safeSnapshot, view.search, shortClassicWindow(safeSnapshot, view.candles));
  renderSnapshotStatus();
}

function renderSnapshotStatus() {
  document.getElementById("structure-chart-state").innerHTML = '<span class="status-chip chip-info">已更新</span>';
  document.getElementById("structure-statusbar").replaceChildren();
}

function updateChartTitle() {
  const titleNode = document.querySelector(".structure-main-head h2");
  if (!titleNode) return;
  const instrument = appState.instrument;
  const source = appState.group === "stock" ? ` · OKX 现货 ${instrument.id.toUpperCase()}` : "";
  titleNode.textContent = `${instrument.code} · ${state.chartTimeframe || appState.selectedTimeframe}${source}`;
}

function attachEvents(loadData) {
  const handlers = [];
  let resizeFrame = null;
  const resize = () => {
    if (resizeFrame !== null) cancelAnimationFrame(resizeFrame);
    resizeFrame = requestAnimationFrame(() => {
      resizeFrame = null;
      // Ignore duplicate resize notifications without disturbing chart focus.
      const box = chartPanel.querySelector(".structure-chart-svg")?.viewBox.baseVal;
      if (box) {
        const { width, height } = chartDimensions(chartPanel);
        if (width === box.width && height === box.height) return;
      }
      renderFromBundle(state.bundle);
    });
  };
  // Navigation collapse changes the container without a window resize. Watch
  // width only: annotation-key height changes must not trigger a render loop.
  const chartPanel = document.getElementById("structure-chart-panel");
  const observer = new ResizeObserver(([entry]) => {
    const rendered = chartPanel?.querySelector("svg")?.viewBox.baseVal.width;
    if (rendered && entry.contentRect.width >= 280 && Math.abs(entry.contentRect.width - rendered) > 1) resize();
  });
  if (chartPanel) observer.observe(chartPanel);
  window.addEventListener("resize", resize, { passive: true });
  handlers.push(() => {
    observer.disconnect();
    window.removeEventListener("resize", resize);
    if (resizeFrame !== null) cancelAnimationFrame(resizeFrame);
  });
  const listen = (selector, eventName, handler) => {
    const node = document.querySelector(selector);
    if (!node) return;
    node.addEventListener(eventName, handler);
    handlers.push(() => node.removeEventListener(eventName, handler));
  };

  const bindDropdown = (node, options) => {
    const dropdown = mountDropdown(node, options);
    handlers.push(() => dropdown.destroy());
  };
  const instrumentRoot = document.querySelector('.dropdown[data-dropdown-id="structure-instrument"]');
  if (instrumentRoot) {
    bindDropdown(instrumentRoot, {
      items: appState.instruments.map((i) => ({ value: i.id, label: `${i.code} · ${i.name}` })),
      value: appState.selectedInstrumentId,
      placeholder: "选择品种",
      onChange: async (v) => {
        if (!appState.instruments.some(item => item.id === v)) return;
        appState.selectedInstrumentId = v;
        persistReferenceSelection(appState);
        await loadData();
      },
    });
  }
  const timeframeRoot = document.querySelector('.dropdown[data-dropdown-id="structure-timeframe"]');
  if (timeframeRoot) {
    bindDropdown(timeframeRoot, {
      items: REFERENCE_TIMEFRAMES.map((t) => ({ value: t, label: t })),
      value: appState.selectedTimeframe,
      placeholder: "选择周期",
      onChange: async (v) => {
        appState.selectedTimeframe = v;
        persistReferenceSelection(appState);
        await loadData();
      },
    });
  }
  const systemRoot = document.querySelector('.dropdown[data-dropdown-id="structure-system"]');
  if (systemRoot) {
    bindDropdown(systemRoot, {
      items: SYSTEMS.map((s) => ({ value: s.key, label: s.label })),
      value: state.selectedSystem,
      placeholder: "选择系统",
      onChange: (v) => {
        state.selectedSystem = v;
        renderFromBundle(state.bundle);
      },
    });
  }
  const confidenceRoot = document.querySelector('.dropdown[data-dropdown-id="structure-confidence"]');
  if (confidenceRoot) {
    bindDropdown(confidenceRoot, {
      items: [{value:"curated",label:"已筛选主形态"}, ...[0, 0.3, 0.5, 0.7].map((c) => ({ value: String(c), label: c.toFixed(2) + "+" }))],
      value: state.confidenceFilter === "curated" ? "curated" : String(state.minConfidence),
      placeholder: "选择形态筛选",
      onChange: (v) => {
        state.confidenceFilter = v === "curated" ? "curated" : "threshold";
        state.minConfidence = v === "curated" ? 0.5 : Number(v || 0);
        renderFromBundle(state.bundle);
      },
    });
  }
  const viewmodeRoot = document.querySelector('.dropdown[data-dropdown-id="structure-viewmode"]');
  if (viewmodeRoot) {
    bindDropdown(viewmodeRoot, {
      items: Object.entries(VIEWPORT_LABELS).map(([k, l]) => ({ value: k, label: l })),
      value: state.viewMode,
      placeholder: "选择视图",
      onChange: (v) => {
        state.viewMode = VIEWPORT_LABELS[v] ? v : "focus";
        appState.write("structureViewportMode", state.viewMode);
        renderFromBundle(state.bundle);
      },
    });
  }

  listen("#structure-sidebar-toggle", "click", () => {
    state.sidebarCollapsed = !state.sidebarCollapsed;
    appState.write("structureSidebarCollapsed", String(state.sidebarCollapsed));
    const button = document.getElementById("structure-sidebar-toggle");
    const panel = document.getElementById("structure-summary-panel");
    if (state.sidebarCollapsed && panel?.contains(document.activeElement)) button?.focus();
    panel.hidden = state.sidebarCollapsed;
    document.querySelector(".structure-overview-grid")?.classList.toggle("is-sidebar-collapsed", state.sidebarCollapsed);
    setDisclosureState(button, !state.sidebarCollapsed);
    renderFromBundle(state.bundle);
  });

  return () => handlers.forEach((dispose) => dispose());
}

// Fetch the adjacent interval once, then republish only the selected parent.
// Both jobs use the existing writer boundary and share the chart's abort scope.
async function refreshBandHistory(instrumentId, timeframe, lower, signal) {
  for (const [page, period] of [["analysis", lower], ["structure", timeframe]]) {
    signal.throwIfAborted();
    const receipt = await api.precomputeHint({
      current_page: page, candidates: [page], instrument_id: instrumentId,
      timeframe: period, visible: true, reason: "neckline_history", priority: 6,
    }, { signal });
    const key = receipt?.queued_keys?.[0];
    if (!key) throw new Error("颈线历史任务未创建");
    await waitForPrecomputeTask(key, { signal, waitForCompletion: true, maxAttempts: 90 });
  }
}

export async function renderStructure() {
  appState = referenceState(document.body.dataset.page, window.location.search);
  const mode = appState.read("structureViewportMode");
  state.viewMode = VIEWPORT_LABELS[mode] ? mode : "focus";
  state.priceMode = appState.read("structurePriceMode") === "line" ? "line" : "candles";
  state.sidebarCollapsed = appState.read("structureSidebarCollapsed") === "true";
  state.bundle = null;
  state.chartTimeframe = null;
  state.selectedSystem = "all";
  state.confidenceFilter = "curated";
  state.minConfidence = 0.5;
  const currentUrl = new URL(window.location.href);
  if (currentUrl.searchParams.has("inspect") || currentUrl.searchParams.has("keep")) {
    currentUrl.searchParams.delete("inspect");
    currentUrl.searchParams.delete("keep");
    window.history.replaceState(window.history.state, "", currentUrl);
  }
  renderShell();
  let disposed = false, readPending = false;
  let activeController = null;
  const referenceController = new AbortController();
  const updateFlow = flowReference(document.getElementById("structure-order-flow"), referenceController.signal);
  let researchDivergence = null;
  const summaryPanel = document.getElementById("structure-summary-panel");
  const summarySkeleton = summaryPanel.innerHTML;
  const chartPanel = document.getElementById("structure-chart-panel");

  function showPlaceholder(pending) {
    state.bundle = null;
    state.chartTimeframe = null;
    updateChartTitle();
    document.getElementById("structure-search-notes").replaceChildren();
    document.getElementById("structure-chart-state").textContent = pending ? "正在更新" : "";
    document.getElementById("structure-statusbar").replaceChildren();
    if (pending && chartPanel.dataset.snapshotState === "pending") return;
    chartPanel.className = "structure-chart-panel";
    delete chartPanel.dataset.snapshotVersion;
    chartPanel.dataset.snapshotState = pending ? "pending" : "unavailable";
    chartPanel.setAttribute("aria-busy", String(pending));
    summaryPanel.setAttribute("aria-busy", String(pending));
    chartPanel.innerHTML = pending ? chartSkeleton(20)
      : '<div class="empty-state" role="status">形态分析暂不可用，稍后自动更新。</div>';
    summaryPanel.innerHTML = pending ? summarySkeleton : '<div class="empty-state">暂无解读</div>';
  }

  const checkedBandWindows = new Map();
  const detachEvents = attachEvents(loadData);

  function loadData({ forceRefresh = false, background = false, signal: outerSignal } = {}) {
    updateFlow(appState);
    if (researchDivergence) void researchDivergence.update({ force: forceRefresh });
    // Cancel immediately, including task polling, when the selection changes.
    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    const signal = outerSignal ? AbortSignal.any([controller.signal, outerSignal]) : controller.signal;
    readPending = true;
    document.getElementById("page-root").dataset.structureFetchState = "reading";
    const requestToken = ++state.requestToken;
    const instrumentId = appState.selectedInstrumentId;
    const timeframe = appState.selectedTimeframe;
    const requestKey = `${instrumentId}:${timeframe}`;
    const current = () => !disposed && !signal.aborted && requestToken === state.requestToken;
    const options = {
      includeGeometry: true,
      candlesLimit: timeframe === "1h" ? 220 : 180,
      signal: signal,
    };
    if (!background || !state.bundle) showPlaceholder(true);
    let rejectedVersion = null;

    function display(bundle) {
      if (!current()) return false;
      checkReferenceInstrument(bundle, instrumentId);
      if (!bundle.snapshot || !chartWindowReady(bundle, timeframe)
          || (rejectedVersion && bundle.snapshot.snapshot_version === rejectedVersion)) {
        showPlaceholder(true);
        return false;
      }
      // The higher period is independently published. A stale parent must
      // never supply geometry, bands or a comparison to a valid local chart.
      if (bundle.higher_timeframe?.is_stale) bundle = { ...bundle, higher_timeframe: null };
      const previous = state.bundle;
      const displayed = (item) => [item.snapshot, item.target_progress, item.retired_pattern,
        item.higher_timeframe, item.candles, item.cache_state, item.is_stale,
        item.freshness_state, item.freshness_message, item.status_message];
      if (previous?.snapshot && (previous === bundle
          || JSON.stringify(displayed(previous)) === JSON.stringify(displayed(bundle)))) return true;
      renderFromBundle(bundle, { fromRead: true });
      if (!previous) {
        revealStagger(chartPanel);
        revealStagger(summaryPanel);
      }
      return true;
    }

    async function checkMissingBandHistory(bundle) {
      // Only fill a genuine archive gap after the primary chart has painted.
      // No lower-period decision or price is ever spliced into the parent.
      const snapshot = bundle.snapshot;
      if (!current() || bundle.is_stale || snapshot?.instrument_id !== instrumentId ||
          snapshot.timeframe !== timeframe) return;
      const missing = snapshot.classic_patterns?.reversal_observations?.find(row =>
        ["no_closed_bars", "discontinuous_history"].includes(row.refinement?.reason));
      const lower = missing?.refinement?.timeframe;
      if (!lower || lower === timeframe) return;
      const windowKey = missing.anchors.map(a => a.time).join("|");
      if (!forceRefresh && checkedBandWindows.get(requestKey) === windowKey) return;
      try {
        await refreshBandHistory(instrumentId, timeframe, lower, signal);
        if (current()) display(await api.getStructureBundle(instrumentId, timeframe, { ...options, force: true }));
      } catch (error) {
        if (current()) console.warn("structure:band-history-unavailable", error);
      } finally {
        if (current()) checkedBandWindows.set(requestKey, windowKey);
      }
    }

    return (async () => {
      try {
        // Bypass the browser TTL on revisits: the server may have invalidated
        // a formerly fresh window or already queued a replacement task.
        let bundle = await api.getStructureBundle(instrumentId, timeframe, { ...options, force: true });
        if (!current()) return;
        const needsRefresh = forceRefresh || !display(bundle);
        if (needsRefresh) {
          rejectedVersion = bundle.snapshot?.snapshot_version;
          showPlaceholder(true);
        }
        let taskKey = needsRefresh ? bundle.refresh_task_key : null;
        const higherTask = bundle.higher_timeframe?.refresh_task_key;
        if (!needsRefresh && !higherTask) {
          await checkMissingBandHistory(bundle);
          return;
        }
        if (forceRefresh || (needsRefresh && !taskKey)) {
          const receipt = await api.precomputeHint({
            current_page: "market-structure",
            instrument_id: instrumentId,
            timeframe,
            candidates: ["structure"],
            visible: true,
            reason: forceRefresh ? "structure_manual_refresh" : "structure_cold_read",
            priority: forceRefresh ? 2 : 4,
          }, { signal: signal });
          taskKey = receipt.queued_keys?.[0];
        }
        if (!current()) return;
        const keys = [...new Set([taskKey, higherTask].filter(Boolean))];
        if (!keys.length) return false;
        const reread = createTaskRereader(async () => {
          if (!current()) return;
          bundle = await api.getStructureBundle(instrumentId, timeframe, { ...options, force: true });
          display(bundle);
        });
        await Promise.allSettled(keys.map((key) => waitForPrecomputeTask(key, {
          signal: signal,
          waitForCompletion: true,
          maxAttempts: 90,
        }).then(reread)));
        if (!current()) return;
        if (!state.bundle) return false;
        await checkMissingBandHistory(state.bundle);
      } catch (error) {
        if (!current() || error?.name === "AbortError") return;
        console.warn("structure:read-unavailable", error);
        showPlaceholder(false);
        return false;
      } finally {
        if (current() && !state.bundle && chartPanel.dataset.snapshotState === "pending") showPlaceholder(false);
      }
    })().finally(() => {
      if (activeController === controller) {
        readPending = false;
        if (!disposed) document.getElementById("page-root").dataset.structureFetchState = "idle";
      }
    });
  }

  const automatic = mountAutomaticRead(({signal}) => loadData({background:true,signal}), {signal: referenceController.signal,isBusy:()=>readPending});
  const loadPromise = loadData().catch((error) => {
    if (!disposed) console.error("structure:initial-load:error", error);
  });

  // The optional Crypto reading has a deep dependency tree. Start the
  // price/structure read first and never load this tree for spot charts.
  if (appState.group === "market") {
    void import("../ui/researchDivergence.js").then(({ mountResearchDivergence }) => {
      if (disposed) return;
      researchDivergence = mountResearchDivergence({
        root: document.getElementById("page-root"), anchor: "#structure-statusbar",
        signal: referenceController.signal,
        selection: () => ({ instrumentId: appState.selectedInstrumentId, timeframe: appState.selectedTimeframe }),
      });
      return researchDivergence.update();
    }).catch((error) => {
      if (disposed) return;
      console.warn("structure:reference-unavailable", error);
      const note = document.createElement("p");
      note.textContent = "研究参考暂时不可用，价格与结构图可独立查看。";
      document.getElementById("structure-statusbar")?.after(note);
    });
  }

  return () => {
    disposed = true;
    referenceController.abort();
    activeController?.abort();
    activeController = null;
    detachEvents?.();
    void loadPromise.catch(() => null);
  };
}
