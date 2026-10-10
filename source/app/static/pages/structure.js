import {
  chartSkeleton,
  escapeHtml,
  formatChartTime,
  formatDateTime,
  formatNumber,
  knowledgeTooltip,
  revealStagger,
  setRoot,
  statusChip,
} from "../core/dom.js";
import { api, invalidateCache } from "../core/api.js";
import { appState, getInstrumentMeta, persistState } from "../core/state.js";
import { rangeStateLabel } from "../core/rangeState.js";
import { FRESHNESS_STATUS_TEXT } from "../core/freshness.js";
import { mountDropdown } from "../ui/dropdown.js";
import { getSeriesColor, getPatternFill } from "../ui/charts.js";

const TIMEFRAMES = ["1h", "4h", "1d", "1w", "1M"];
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

function getStoredViewportMode() {
  try {
    return localStorage.getItem("structureViewportMode") || "focus";
  } catch {
    return "focus";
  }
}

const state = {
  selectedSystem: "all",
  minConfidence: 0.5,
  viewMode: getStoredViewportMode(),
  requestToken: 0,
  recoveryKeys: new Set(),
  bundle: null,
  fetchInFlight: false,
};

if (!VIEWPORT_LABELS[state.viewMode]) {
  state.viewMode = "focus";
}

const BIAS_LABELS = {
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
  confirmed: "已确认",
  candidate: "候选",
  armed: "待确认",
  invalidated: "失效",
  expired: "过期",
  high: "高",
  medium: "中",
  low: "低",
};

const REGIME_LABELS = {
  trend: "趋势",
  balance: "区间状态待分类",
  transition: "过渡",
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
  const instrument = getInstrumentMeta(appState.selectedInstrumentId);
  return setRoot(`
    <section class="structure-page structure-page-compact">
      <section class="hero-card structure-toolbar-card" aria-label="形态结构筛选与数据状态">
        <div class="toolbar-grid">
          <label class="field">
            <span>交易品种</span>
            <button class="dropdown"
                    data-dropdown-id="structure-instrument"
                    data-dropdown-size="default"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${(() => { const m = appState.instruments.find(i => i.id === appState.selectedInstrumentId); return m ? `${m.code} · ${m.name}` : ""; })()}</span>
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
            <span>最低置信度 ${knowledgeTooltip("Minimum Confidence Filter", "tone-neutral")}</span>
            <button class="dropdown"
                    data-dropdown-id="structure-confidence"
                    data-dropdown-size="default"
                    type="button"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${Number(state.minConfidence || 0).toFixed(2)}+</span>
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
            <button id="structure-refresh" class="primary-button compact">手动刷新快照</button>
          </div>
        </div>
      </section>

      <section class="structure-overview-grid">
        <article class="card structure-main-card">
          <div class="structure-main-head">
            <div>
              <p class="eyebrow">形态叠加图</p>
              <h2>${escapeHtml(instrument.code)} · ${escapeHtml(appState.selectedTimeframe)}</h2>
            </div>
            <div id="structure-chart-state" class="structure-chart-state" aria-live="polite"></div>
          </div>
          <div id="structure-statusbar" class="structure-chart-status" aria-live="polite"></div>
          <div id="structure-chart-panel" class="structure-chart-panel loading">正在加载结构快照…</div>
        </article>

        <!-- 解耦批视觉修缮（2026-10-11）：右侧系统摘要卡在快照到达前渲染
             骨架占位，不再是一张纯空白卡片（§7.10 可用态构图）。 -->
        <article class="card structure-summary-card" id="structure-summary-panel" aria-busy="true">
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

    </section>
  `);
}

function formatAxisPrice(value) {
  if (!Number.isFinite(value)) return "-";
  if (Math.abs(value) >= 1000) return formatNumber(value, 0);
  if (Math.abs(value) >= 10) return formatNumber(value, 2);
  return formatNumber(value, 2); // 最多2位小数
}

function formatAxisTime(value, timeframe) {
  if (timeframe === "1h" || timeframe === "4h") {
    return formatChartTime(value);
  }
  const formatted = formatChartTime(value, timeframe === "1M");
  if (formatted === "-") return "";
  if (timeframe === "1M") return formatted.slice(0, 7);
  return formatted.slice(0, 5);
}

function buildChartScale(candles, width, height, minPrice, maxPrice, { compactAxis = false } = {}) {
  // 窄容器时压缩刻度边距,给绘图区留出空间;字号保持 CSS 像素不变。
  const margin = compactAxis
    ? { top: 34, right: 14, bottom: 50, left: 52 }
    : { top: 42, right: 28, bottom: 58, left: 78 };
  const plot = {
    x: margin.left,
    y: margin.top,
    width: width - margin.left - margin.right,
    height: height - margin.top - margin.bottom,
  };
  const rawRange = Math.max(maxPrice - minPrice, Math.abs(maxPrice) * 0.01, 1);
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
      if (!Number.isFinite(close)) {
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
      const label = formatAxisTime(candles[index]?.ts_open, appState.selectedTimeframe);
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

function nearestCandleIndex(candles, tsValue, fallbackIndex = 0) {
  const target = normalizeTs(tsValue);
  if (target === null || !candles.length) return fallbackIndex;
  let bestIndex = 0;
  let bestDistance = Number.POSITIVE_INFINITY;
  candles.forEach((candle, index) => {
    const ts = normalizeTs(candle.ts_open);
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
  const tolerance = Math.max(Math.abs(upper - lower) * 0.002, Math.abs(price) * 0.00001, 0.01);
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
  return VIEWPORT_CONFIG[appState.selectedTimeframe] || VIEWPORT_CONFIG["1d"];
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

function visibleGeometryForViewport(geometry, candles, offset) {
  return geometry
    .map((item) => {
      const points = getGeometryPoints(item);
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

function buildLegendMarkup(availability) {
  const helpText = {
    price: "收盘价只连接每根 K 线的收盘价格，不代表该周期完整的最高价与最低价范围。",
    swing: "摆动高点取对应 K 线最高价，摆动低点取对应 K 线最低价，因此可能高于或低于同期收盘线；虚线只表示摆动顺序，不代表中间时点的实际价格。",
  };
  const helpX = { price: 88, swing: 142 };
  const items = Object.entries(CHART_SERIES)
    .filter(([key]) => key !== "fused" && availability[key]);
  return items.map(
    ([key, series], index) => `
      <g transform="translate(${78 + index * 168}, 22)" class="${helpText[key] ? "structure-legend-help" : ""}">
        ${helpText[key] ? `<title>${escapeHtml(helpText[key])}</title>` : ""}
        <line x1="0" y1="0" x2="28" y2="0" stroke="${series.color}" stroke-width="${series.width}" stroke-dasharray="${series.dash}"></line>
        ${key === "swing" ? `<circle cx="0" cy="0" r="3.5" fill="${series.color}" stroke="#fbfcfe" stroke-width="1.4"></circle><circle cx="28" cy="0" r="3.5" fill="${series.color}" stroke="#fbfcfe" stroke-width="1.4"></circle>` : ""}
        <text class="structure-svg-axis structure-axis-label" x="36" y="4">${escapeHtml(series.label)}</text>
        ${helpText[key] ? `<text class="structure-legend-help-icon" x="${helpX[key]}" y="4">ⓘ</text>` : ""}
      </g>
    `).join("");
}

function buildLayerToggleMarkup() {
  return `
    <div class="structure-legend-toggles">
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
  if (state.bundle?.snapshot) {
    renderChart(state.bundle.snapshot, normalizeCandles(state.bundle.candles || state.bundle.snapshot?.candles || []));
  }
};

function classicPatternCandidates(classicPatterns) {
  if (!classicPatterns || classicPatterns.version !== "classic-pattern-region-v1") return [];
  return [classicPatterns.primary, ...(classicPatterns.candidates || [])].filter(Boolean);
}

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
  const primary = snapshot?.classic_patterns?.primary;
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

  const breakout = finiteLevel(levels.breakout_confirm);
  const breakdown = finiteLevel(levels.breakdown_confirm);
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
      message: "最新收盘价站上经典图形突破确认位，后续重点观察回踩是否守住突破位；这不等同于综合系统已经转强。",
    };
  }
  if (Number.isFinite(breakdown) && close < breakdown && (resolved === null || /breakdown/i.test(resolved))) {
    return {
      state: "breakdown",
      label: "经典图形下破",
      close,
      level: breakdown,
      break_index: confirmedBreakIndex ?? firstCrossIndex(candles, breakdown, "below", patternStartIndex),
      message: "最新收盘价跌破经典图形下沿确认位，旧区间支撑已被破坏。系统已结合综合结构方向给出具体执行权限判断。",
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

function buildCurrentPriceGuideMarkup(guide, textDecision) {
  if (!guide) return "";
  const levelText = Number.isFinite(guide.level) ? `关键位 ${formatNumber(guide.level, 2)}` : "";
  const closeText = Number.isFinite(guide.close) ? `最新收盘 ${formatNumber(guide.close, 2)}` : "";
  const decision = textDecision || {};
  const boundaryText = decision.boundary_valid
    && Number.isFinite(Number(decision.lower_boundary))
    && Number.isFinite(Number(decision.upper_boundary))
    ? `${decision.pattern_label || "形态边界"} ${formatNumber(decision.lower_boundary, 2)}–${formatNumber(decision.upper_boundary, 2)}`
    : "";
  const headline = decision.headline || guide.label || "当前价格位置";
  const message = decision.message || guide.message || "";
  const permissionLabel = decision.permission_label || "";
  const nextTrigger = decision.next_trigger || "";
  const tone = decision.tone || guide.state || "neutral";
  return `
    <div class="structure-price-guide guide-${escapeHtml(tone)}">
      <strong>${escapeHtml(headline)}</strong>
      <span>${escapeHtml([closeText, boundaryText, levelText].filter(Boolean).join(" ｜ "))}</span>
      <p>${escapeHtml(message)}</p>
      ${nextTrigger ? `<p class="muted">下一触发：${escapeHtml(nextTrigger)}</p>` : ""}
      ${permissionLabel ? `<span class="status-chip chip-neutral">执行权限：${escapeHtml(permissionLabel)}</span>` : ""}
    </div>
  `;
}

function suppressBrokenClassicOverlay(guide) {
  return false;
}

function suppressInvalidatedChannelOverlay(item, guide) {
  if (!["breakout", "breakdown", "invalidated"].includes(guide?.state)) return false;
  const meta = item.meta_json || item.meta || {};
  const patternType = meta.pattern_type || item.pattern_type || item.structure_type;
  if (patternType !== "channel") return false;
  const role = meta.role || "";
  return role === "pattern_region" || role === "upper_boundary" || role === "lower_boundary";
}

function buildGuideMarkerMarkup(guide, scale) {
  if (!Number.isFinite(guide?.level)) return "";
  const y = scale.yForPrice(guide.level);
  if (!Number.isFinite(y)) return "";
  const color = guide.state === "breakout" ? "#0f8f7d" : "#c66622";
  return `
    <line x1="${scale.plot.x}" y1="${y.toFixed(2)}" x2="${(scale.plot.x + scale.plot.width).toFixed(2)}" y2="${y.toFixed(2)}" stroke="${color}" stroke-width="2" stroke-dasharray="7 5" opacity="0.82"></line>
    <text class="structure-svg-axis structure-guide-label" x="${(scale.plot.x + scale.plot.width - 6).toFixed(2)}" y="${(y - 14).toFixed(2)}" text-anchor="end">${escapeHtml(guide.label || "关键位")}</text>
  `;
}

function classicPatternsToGeometry(classicPatterns) {
  return classicPatternCandidates(classicPatterns).filter((candidate) => candidate?.renderable !== false).flatMap((candidate) => {
    const role = candidate.display_role || "candidate";
    const region = candidate.region || {};
    const fillToken = region.fill_token || "patternNeutral";
    const tooltip = classicPatternTooltip(candidate);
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
        visible_by_default: role === "primary",
        extend_to_latest: false,
      },
    }));
    return [regionGeometry, ...lineGeometry];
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
      const isClassicBoundary = role === "upper_boundary" || role === "lower_boundary" || role === "neckline" || role === "resistance" || role === "support";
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
        const polyBreakX = priceGuide && ["breakout", "breakdown", "invalidated"].includes(priceGuide.state)
          && Number.isInteger(priceGuide.break_index)
            ? scale.xForIndex(priceGuide.break_index)
            : null;
        const clippedPoly = polyBreakX !== null
          ? polyPoints.map((p) => (p.x > polyBreakX ? { x: polyBreakX, y: p.y } : p))
          : polyPoints;
        if (clippedPoly.length < 3) return "";
        const polyCoords = clippedPoly.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
        const title = meta.tooltip || meta.pattern_type || "";
        return `<polygon points="${polyCoords}" fill="${fillColor}" stroke="${strokeColor}" stroke-width="1.2" opacity="${boundaryAlpha}"${strokeDash ? ` stroke-dasharray="${strokeDash}"` : ""}><title>${escapeHtml(title)}</title></polygon>`;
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
              `${appState.selectedTimeframe}｜${kind}`,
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
      const candidateLabel = "";
      return `<path d="${path}" fill="none" stroke="${strokeColor}" stroke-width="${strokeWidth}" opacity="${opacity}"${strokeDash ? ` stroke-dasharray="${strokeDash}"` : ""} stroke-linecap="round" stroke-linejoin="round">${title}</path>${markers}${observationLabel}${candidateLabel}`;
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
  // 2026-07-25: when a profile label (POC / VAH / VAL) would render
  // within 18px of the guide label (经典图形上破 / 下破 / 失效), flip
  // the profile label below the line. Without this offset the two
  // labels stack on top of one another and become unreadable.
  const guideY = Number.isFinite(priceGuide?.level) ? scale.yForPrice(priceGuide.level) : null;
  return uniqueLevels
    .map((item) => {
      const y = scale.yForPrice(item.price);
      if (!Number.isFinite(y)) return "";
      const label = String(item.label).toUpperCase().includes("VAH")
        ? "VAH"
        : String(item.label).toUpperCase().includes("VAL")
          ? "VAL"
          : String(item.label).toUpperCase().includes("POC")
            ? "POC"
            : "Profile";
      const opacity = label === "POC" ? 0.85 : 0.5;
      // Label position: default above the line. If a guide label is
      // nearby (within ~18px), push this label below the line so the
      // two don't visually merge.
      const labelAbove = guideY === null || Math.abs(y - guideY) > 18;
      const labelY = labelAbove ? (y - 6) : (y + 14);
      return `
        <line x1="${scale.plot.x}" y1="${y.toFixed(2)}" x2="${(scale.plot.x + scale.plot.width).toFixed(2)}" y2="${y.toFixed(2)}" stroke="${CHART_SERIES.profile.color}" stroke-width="${label === "POC" ? 2.4 : 1.6}" stroke-dasharray="8 7" opacity="${opacity}"></line>
		        <text class="structure-svg-axis structure-profile-label" x="${(scale.plot.x + scale.plot.width - 6).toFixed(2)}" y="${labelY.toFixed(2)}" text-anchor="end">${escapeHtml(label)} ${escapeHtml(formatAxisPrice(item.price))}</text>
      `;
    })
    .join("");
}

function renderChart(snapshot, candles) {
  const chartPanel = document.getElementById("structure-chart-panel");
  const contractGeometry = classicPatternsToGeometry(snapshot.classic_patterns);
  const rawGeometry = contractGeometry.length
    ? (snapshot.geometry || []).filter((item) => item.system !== "classic").concat(contractGeometry)
    : (snapshot.geometry || []);
  const geometry = rawGeometry.filter((item) => {
    const confidence = Number(item.meta_json?.confidence ?? item.meta?.confidence ?? 1);
    return matchesSelectedSystem(item.system) && confidence >= state.minConfidence;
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
    .filter((value) => Number.isFinite(value));
  if (!candlePrices.length) {
    chartPanel.className = "structure-chart-panel empty";
    chartPanel.innerHTML = `<div class="empty-state">当前 K 线价格无效，暂时无法绘制结构图。</div>`;
    return;
  }
  const candleMin = Math.min(...candlePrices);
  const candleMax = Math.max(...candlePrices);
  const candleSpan = Math.max(candleMax - candleMin, Math.abs(candleMax) * 0.01, 1);
  const overlayMin = candleMin - candleSpan * 0.5;
  const overlayMax = candleMax + candleSpan * 0.5;
  const overlayPrices = visibleGeometry
    .flatMap((item) => getGeometryPoints(item).map(pointPrice))
    .filter((value) => value !== null && value >= overlayMin && value <= overlayMax);
  const prices = [...candlePrices, ...overlayPrices];
  const minPrice = Math.min(...prices);
  const maxPrice = Math.max(...prices);
  // 2026-09-04 (ui-audit P1#3): SVG 尺寸随容器实际宽度重算,不再固定
  // 1040×520 后整体缩小(390px 视口下 0.275 倍缩放,轴标签只剩 ~3.3px,
  // §7.9 图表可读性)。窄宽度下减少 x 轴标签数量并压缩左右边距,保持
  // 屏幕字号恒定。
  // Measure the inner content box (clientWidth includes padding; the SVG
  // lives inside it). When the panel still carries its loading text the
  // measurement falls back to the card, then to a sane desktop default.
  const measureHost = chartPanel?.isConnected
    ? chartPanel
    : document.getElementById("structure-chart-panel");

  const hostCS = measureHost ? getComputedStyle(measureHost) : null;
  const innerWidth = measureHost && hostCS
    ? measureHost.clientWidth
      - (parseFloat(hostCS.paddingLeft) || 0)
      - (parseFloat(hostCS.paddingRight) || 0)
    : 0;
  const containerWidth = Math.max(
    280,
    Math.min(1280, Math.round(innerWidth || 1040)),
  );
  const width = containerWidth;
  const height = Math.round(Math.max(360, Math.min(520, width * 0.5)));
  const compactAxis = width < 640;
  const scale = buildChartScale(visibleCandles, width, height, minPrice, maxPrice, { compactAxis });
  const pricePath = buildLinePath(visibleCandles, scale);
  const overlayMarkup = buildOverlayMarkup(visibleGeometry, visibleCandles, scale, priceGuide);
  const profileMarkup = buildMarketProfileMarkup(visibleGeometry, scale, priceGuide);
  const guideMarkerMarkup = buildGuideMarkerMarkup(priceGuide, scale);
  const overlayCount = visibleGeometry.filter((item) => item.system !== "profile").length;
  const profileCount = visibleGeometry.filter((item) => item.system === "profile").length;
  const classicCount = visibleGeometry.filter((item) => item.system === "classic").length;
  const coverageLabel = viewport.coverage ? `${(viewport.coverage * 100).toFixed(1)}%` : "-";

  chartPanel.className = "structure-chart-panel";
  chartPanel.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" class="structure-chart-svg${compactAxis ? " is-compact" : ""}" style="width: ${width}px; height: ${height}px;" role="img" aria-label="形态结构图">
      ${buildAxisMarkup(visibleCandles, scale, { compactAxis })}
      ${buildLegendMarkup(availability)}
      <path d="${pricePath}" fill="none" stroke="${CHART_SERIES.price.color}" stroke-width="${CHART_SERIES.price.width}" stroke-linecap="round" stroke-linejoin="round"></path>
      ${profileMarkup}
      ${overlayMarkup}
      ${guideMarkerMarkup}
    </svg>
    ${invalidSwingPointCount > 0 ? `<div class="structure-geometry-warning" role="status">部分摆动点与 K 线无法对齐，已隐藏 ${invalidSwingPointCount} 个异常节点。</div>` : ""}
    ${buildCurrentPriceGuideMarkup(priceGuide, snapshot.overall?.text_decision)}
    <div class="structure-chart-footer">
      ${buildLayerToggleMarkup()}
      <div class="structure-chart-meta">
        <span>快照版本：${escapeHtml(snapshot.snapshot_version || "-")}</span>
        <span>视图：${escapeHtml(VIEWPORT_LABELS[state.viewMode] || VIEWPORT_LABELS.focus)}</span>
        <span>可见 K 线：${visibleCandles.length}/${candles.length}</span>
        <span>结构线：${overlayCount}</span>
        <span>图形：${classicCount}</span>
        <span>市场轮廓：${profileCount ? "POC/VAH/VAL" : "未绘制"}</span>
        <span>覆盖率：${coverageLabel}</span>
        ${viewport.autoFocused ? `<span>自动聚焦：${coverageLabel}</span>` : ""}
      </div>
    </div>
  `;
}

function renderSummary(snapshot) {
  const overall = snapshot.overall || {};
  const marketStateLabel = overall.range_state && overall.range_state !== "NONE"
    ? rangeStateLabel(overall)
    : labelFor(REGIME_LABELS, overall.regime);
  const systems = Array.isArray(snapshot.systems) ? snapshot.systems : [];
  const panel = document.getElementById("structure-summary-panel");
  const orderedSystems = ["swing", "classic", "profile"].map((key) => systems.find((item) => item.system === key) || null);

  panel.innerHTML = `
    <div class="structure-summary-grid">
      <article class="structure-summary-tile structure-summary-overall">
        <div class="structure-summary-head">
          <div>
            <p class="eyebrow">综合判断</p>
            <h3 class="structure-summary-title">${escapeHtml(labelFor(BIAS_LABELS, overall.overall_bias))}</h3>
          </div>
          ${overall.conflict_state ? `<div class="warning-banner structure-mini-warning">系统之间存在方向冲突，结论已做降级处理。</div>` : ""}
        </div>
        <div class="metric-grid metric-grid-compact structure-summary-metrics">
          <div class="metric-box"><span>综合分数</span><strong>${escapeHtml(formatNumber(overall.overall_score ?? overall.score ?? 0, 2))}</strong></div>
          <div class="metric-box"><span>综合置信度</span><strong>${escapeHtml(formatNumber(overall.overall_confidence ?? overall.confidence, 2))}</strong></div>
          <div class="metric-box structure-market-state"><span>市场状态</span><strong>${escapeHtml(marketStateLabel)}</strong><small>${escapeHtml(overall.range_basis?.[0] || "")}</small></div>
        </div>
        ${
          overall.meaning
            ? `<div class="structure-copy structure-summary-copy">
                <p>${escapeHtml(overall.meaning)}</p>
                ${overall.need_confirmation ? `<p>${escapeHtml(overall.need_confirmation)}</p>` : ""}
                ${overall.invalidation ? `<p>${escapeHtml(overall.invalidation)}</p>` : ""}
                ${overall.suggested_mode ? `<p>${escapeHtml(overall.suggested_mode)}</p>` : ""}
              </div>`
            : ""
        }
      </article>

      ${orderedSystems
        .map((system) => {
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
                <div class="structure-inline-metrics">
                  <span>有效分 -</span>
                  <span>权重 -</span>
                  <span>贡献 -</span>
                  <span>证据 -</span>
                </div>
                <ul class="plain-list compact">
                  <li>该系统卡片暂未落入当前快照，页面会自动尝试补刷新。</li>
                </ul>
              </article>
            `;
          }
          const reasons = normalizeTextList(system.top_reasons || system.drivers_json).slice(0, 2);
          return `
            <article class="structure-summary-tile structure-system-merge">
              <div class="structure-system-merge-head">
                <div>
                  <p class="eyebrow">${escapeHtml(labelFor(SYSTEM_LABELS, system.system))}</p>
                  <strong class="structure-system-title">${escapeHtml(labelFor(BIAS_LABELS, system.direction || system.bias))}</strong>
                </div>
                ${statusChip(labelFor(STATUS_LABELS, system.status || "confirmed"), chipToneForDirection(system.direction || system.bias))}
              </div>
              <div class="structure-inline-metrics">
                <span>有效分 ${escapeHtml(formatNumber(system.effective_score ?? system.score ?? 0, 2))}</span>
                <span>权重 ${escapeHtml(formatNumber(system.weight ?? 0, 2))}</span>
                <span>贡献 ${escapeHtml(formatNumber(system.weighted_contribution ?? 0, 2))}</span>
                <span>证据 ${escapeHtml(String(system.evidence_count ?? 0))}</span>
              </div>
              <ul class="plain-list compact">
                ${(reasons.length ? reasons : ["暂无额外说明"]).map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
              </ul>
            </article>
          `;
        })
        .join("")}
    </div>
  `;
}

function renderFromBundle(bundle) {
  if (!bundle) {
    return;
  }
  updateChartTitle();
  state.bundle = bundle;
  const candles = normalizeCandles(bundle.candles);
  const snapshot = bundle.snapshot || null;
  if (!snapshot) {
    const chartPanel = document.getElementById("structure-chart-panel");
    const summaryPanel = document.getElementById("structure-summary-panel");
    if (candles.length) {
      chartPanel.dataset.snapshotState = "price-only";
      const fallbackSnapshot = {
        active_items: [],
        systems: [],
        geometry: [],
        diagnostics: {},
        overall: {
          overall_bias: "uncertain",
          score: 0,
          confidence: null,
          meaning: appState.selectedTimeframe === "1M"
            ? "月线样本不足，当前仅展示价格走势；结构判断等待更多 K 线。"
            : "结构快照暂不可用，当前先展示价格走势。",
        },
        snapshot_version: `${appState.selectedTimeframe}-price-only`,
      };
      renderChart(fallbackSnapshot, candles);
      renderSummary(fallbackSnapshot);
      renderStatus(bundle.status_message || fallbackSnapshot.overall.meaning, bundle.cache_state === "missing" ? "warning" : "neutral");
      return;
    }
    if (chartPanel) {
      chartPanel.className = "structure-chart-panel empty";
      chartPanel.innerHTML = `<div class="empty-state">当前还没有可用的结构快照，请先手动刷新。</div>`;
    }
    if (summaryPanel) {
      summaryPanel.innerHTML = `
        <article class="structure-summary-tile">
          <p class="eyebrow">缓存状态</p>
          <h3>${escapeHtml(bundle.cache_state === "missing" ? "缺少快照" : "暂无结构结果")}</h3>
          <p class="structure-copy">${escapeHtml(bundle.status_message || `当前仅能展示${FRESHNESS_STATUS_TEXT.cached}，请手动刷新结构快照。`)}</p>
        </article>
      `;
    }
    renderStatus(bundle.status_message || "当前尚无结构快照，请手动刷新。", bundle.cache_state === "missing" ? "warning" : "neutral");
    return;
  }
  const safeSnapshot = {
    active_items: [],
    systems: [],
    geometry: [],
    diagnostics: {},
    overall: {},
    ...snapshot,
  };
  document.getElementById("structure-chart-panel").dataset.snapshotState = "ready";
  renderChart(safeSnapshot, candles);
  // 2026-09-04 (P1#3): first render can measure the panel while it still
  // carries the loading-shell width. Once this frame lays out, re-render
  // once if the real inner width diverges from the rendered SVG width.
  requestAnimationFrame(() => {
    const panel = document.getElementById("structure-chart-panel");
    const svg = panel?.querySelector(".structure-chart-svg");
    if (!panel || !svg) return;
    const cs = getComputedStyle(panel);
    const inner = panel.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0);
    const rendered = svg.viewBox.baseVal.width;
    if (inner >= 280 && Math.abs(inner - rendered) > 1) {
      renderChart(safeSnapshot, candles);
    }
  });
  renderSummary(safeSnapshot);
  const lastCandleTs = candles[candles.length - 1]?.ts_open;
  const scopeLabel = state.selectedSystem === "all" ? "综合判断" : labelFor(SYSTEM_LABELS, state.selectedSystem);
  const freshnessMessage = bundle.freshness_message || "";
  const freshnessTone = bundle.freshness_state === "stale" || bundle.freshness_state === "lagging" ? "warning" : "neutral";
  renderStatus(
    freshnessMessage && bundle.freshness_state !== "fresh"
      ? freshnessMessage
      : bundle.status_message ||
      `快照时间：${formatDateTime(safeSnapshot.generated_at || safeSnapshot.overall?.last_updated_at)} ｜ 最新价格时间：${formatDateTime(lastCandleTs)} ｜ 当前范围：${scopeLabel}`,
    bundle.is_stale ? "warning" : freshnessTone,
    { available: true },
  );
}

function renderStatus(message, tone = "neutral", { available = false } = {}) {
  const el = document.getElementById("structure-statusbar");
  const state = document.getElementById("structure-chart-state");
  if (state) {
    const label = available
      ? tone === "warning" ? "缓存可用 · 待更新" : "快照可用 · 自动维护"
      : tone === "loading" || tone === "info" ? "快照更新中" : "快照需关注";
    const chipTone = available && tone !== "warning" ? "chip-info" : tone === "danger" ? "chip-danger" : "chip-warning";
    state.innerHTML = `<span class="status-chip ${chipTone}">${escapeHtml(label)}</span>`;
  }
  const showDetail = !available || tone === "warning" || tone === "danger";
  el.innerHTML = showDetail && message ? `<div class="status-banner status-${tone}">${escapeHtml(message)}</div>` : "";
}

function updateChartTitle() {
  const titleNode = document.querySelector(".structure-main-head h2");
  if (!titleNode) return;
  const instrument = getInstrumentMeta(appState.selectedInstrumentId);
  titleNode.textContent = `${instrument.code} · ${appState.selectedTimeframe}`;
}

function attachEvents(loadData) {
  const handlers = [];
  const listen = (selector, eventName, handler) => {
    const node = document.querySelector(selector);
    if (!node) return;
    node.addEventListener(eventName, handler);
    handlers.push(() => node.removeEventListener(eventName, handler));
  };

  const instrumentRoot = document.querySelector('.dropdown[data-dropdown-id="structure-instrument"]');
  if (instrumentRoot) {
    mountDropdown(instrumentRoot, {
      items: appState.instruments.map((i) => ({ value: i.id, label: `${i.code} · ${i.name}` })),
      value: appState.selectedInstrumentId,
      placeholder: "选择品种",
      onChange: async (v) => {
        appState.selectedInstrumentId = v;
        persistState();
        await loadData();
      },
    });
  }
  const timeframeRoot = document.querySelector('.dropdown[data-dropdown-id="structure-timeframe"]');
  if (timeframeRoot) {
    mountDropdown(timeframeRoot, {
      items: TIMEFRAMES.map((t) => ({ value: t, label: t })),
      value: appState.selectedTimeframe,
      placeholder: "选择周期",
      onChange: async (v) => {
        appState.selectedTimeframe = v;
        persistState();
        await loadData();
      },
    });
  }
  const systemRoot = document.querySelector('.dropdown[data-dropdown-id="structure-system"]');
  if (systemRoot) {
    mountDropdown(systemRoot, {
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
    mountDropdown(confidenceRoot, {
      items: [0, 0.3, 0.5, 0.7].map((c) => ({ value: String(c), label: c.toFixed(2) + "+" })),
      value: String(state.minConfidence),
      placeholder: "选择置信度",
      onChange: (v) => {
        state.minConfidence = Number(v || 0);
        renderFromBundle(state.bundle);
      },
    });
  }
  const viewmodeRoot = document.querySelector('.dropdown[data-dropdown-id="structure-viewmode"]');
  if (viewmodeRoot) {
    mountDropdown(viewmodeRoot, {
      items: Object.entries(VIEWPORT_LABELS).map(([k, l]) => ({ value: k, label: l })),
      value: state.viewMode,
      placeholder: "选择视图",
      onChange: (v) => {
        state.viewMode = VIEWPORT_LABELS[v] ? v : "focus";
        localStorage.setItem("structureViewportMode", state.viewMode);
        renderFromBundle(state.bundle);
      },
    });
  }

  listen("#structure-refresh", "click", async () => {
    const button = document.getElementById("structure-refresh");
    if (button) {
      button.disabled = true;
      button.textContent = "生成中";
    }
    try {
      renderStatus("正在拉取 K 线并生成结构快照", "loading");
      invalidateCache("/marketdata/candles");
      invalidateCache("/market-prices/marks/latest");
      await api.refreshStructure(appState.selectedInstrumentId, appState.selectedTimeframe);
      await loadData({ forceRefresh: true });
    } finally {
      if (button) {
        button.disabled = false;
        button.textContent = "手动刷新快照";
      }
    }
  });

  return () => handlers.forEach((dispose) => dispose());
}

export async function renderStructure() {
  const currentUrl = new URL(window.location.href);
  if (currentUrl.searchParams.has("inspect") || currentUrl.searchParams.has("keep")) {
    currentUrl.searchParams.delete("inspect");
    currentUrl.searchParams.delete("keep");
    window.history.replaceState(window.history.state, "", currentUrl);
  }
  renderShell();
  let disposed = false;
  let activeController = null;
  // 2026-08-11: debounce rapid instrument/timeframe switching to prevent
  // request queue buildup that leaves the chart panel blank.
  let debounceTimer = null;
  let lastRequestedKey = null;
  const detachEvents = attachEvents(loadData);

  function loadData({ forceRefresh = false } = {}) {
    // 2026-08-11: debounce — clear pending timer so rapid switching only
    // triggers ONE final request instead of a queue that leaves the
    // chart panel blank.
    if (debounceTimer) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
    const instrumentId = appState.selectedInstrumentId;
    const timeframe = appState.selectedTimeframe;
    const requestKey = `${instrumentId}:${timeframe}`;
    lastRequestedKey = requestKey;

    const run = async () => {
      if (disposed || lastRequestedKey !== requestKey) return;
      await _fetchAndRender(requestKey, forceRefresh);
    };
    // 2026-10-11（加载归因批）：300ms debounce 只用于合并连点——有 pending
    // 计时器或请求在途时才走延迟路径。首次加载与空闲切换立即执行，去掉每次
    // 固定的 300ms 起步延迟；慢请求不覆盖新渲染仍由 requestToken +
    // AbortController 保证。
    if (!debounceTimer && !state.fetchInFlight) {
      void run();
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      debounceTimer = setTimeout(async () => {
        debounceTimer = null;
        if (disposed || lastRequestedKey !== requestKey) { resolve(); return; }
        await run();
        resolve();
      }, 300);
    });
  }

  async function _fetchAndRender(requestKey, forceRefresh) {
    const requestToken = ++state.requestToken;
    state.fetchInFlight = true;
    const [instrumentId, timeframe] = requestKey.split(":");
    const limit = timeframe === "1h" ? 220 : 180;

    updateChartTitle();
    // 2026-08-11: show chart skeleton instead of plain text
    const chartPanel = document.getElementById("structure-chart-panel");
    if (chartPanel && requestToken === state.requestToken) {
      chartPanel.className = "structure-chart-panel";
      chartPanel.innerHTML = chartSkeleton(20);
    }
    renderStatus("正在加载结构快照…", "info");

    try {
      activeController?.abort();
      activeController = new AbortController();
      let bundle = await api.getStructureBundle(instrumentId, timeframe, {
        includeGeometry: true,
        candlesLimit: limit,
        force: forceRefresh,
        signal: activeController.signal,
      });

      const recoveryKey = `${instrumentId}:${timeframe}`;
      const candles = normalizeCandles(bundle.candles);
      if (
        !forceRefresh &&
        !state.recoveryKeys.has(recoveryKey) &&
        (bundle.cache_state === "missing" || candles.length === 0)
      ) {
        state.recoveryKeys.add(recoveryKey);
        renderStatus("正在拉取 K 线并生成结构快照", "loading");
        try {
          await api.refreshStructure(instrumentId, timeframe);
          // 轮询等待后台计算完成（最多 30 秒，每 3 秒一次）
          const maxAttempts = 10;
          for (let attempt = 0; attempt < maxAttempts; attempt++) {
            await new Promise((r) => setTimeout(r, 3000));
            if (disposed || requestToken !== state.requestToken || lastRequestedKey !== requestKey) return;
            bundle = await api.getStructureBundle(instrumentId, timeframe, {
              includeGeometry: true,
              candlesLimit: limit,
              force: true,
              signal: activeController.signal,
            });
            const newCandles = normalizeCandles(bundle.candles);
            if (bundle.cache_state !== "missing" && newCandles.length > 0) break;
            renderStatus(`正在生成结构快照… (${attempt + 1}/${maxAttempts})`, "loading");
          }
        } catch (recoveryError) {
          console.warn("structure:auto-recovery:failed", recoveryError);
        }
      }

      if (disposed || requestToken !== state.requestToken || lastRequestedKey !== requestKey) return;
      renderFromBundle(bundle);
      revealStagger(document.getElementById("structure-chart-panel"));
      revealStagger(document.getElementById("structure-summary-panel"));
    } catch (error) {
      if (error?.name === "AbortError" || error?.name === "TimeoutError") {
        return;
      }
      if (disposed) return;

      console.error("structure:renderer:error", error);
      document.getElementById("structure-chart-panel").className = "structure-chart-panel error";
      document.getElementById("structure-chart-panel").innerHTML = `<div class="error-state">形态结构加载失败。<br>${escapeHtml(String(error.message || error))}</div>`;
      document.getElementById("structure-summary-panel").innerHTML = `
        <article class="structure-summary-tile">
          <p class="eyebrow">加载失败</p>
          <h3>结构快照暂时不可用</h3>
          <p class="structure-copy">${escapeHtml(String(error.message || error))}</p>
        </article>
      `;
      renderStatus("结构快照读取失败，请稍后重试。", "danger");
    } finally {
      state.fetchInFlight = false;
    }
  }

  const loadPromise = loadData().catch((error) => {
    if (!disposed) console.error("structure:initial-load:error", error);
  });

  return () => {
    disposed = true;
    if (debounceTimer) { clearTimeout(debounceTimer); debounceTimer = null; }
    activeController?.abort();
    activeController = null;
    detachEvents?.();
    void loadPromise.catch(() => null);
  };
}
