import { findKnowledgeTerm } from "./knowledge.js";
import {
  EXPIRED_AFTER_SECONDS,
  freshnessLabel,
} from "./freshness.js";

const IMPACT_META = {
  bullish: { label: "偏多", className: "impact-bullish", tooltipTone: "tone-bullish" },
  neutral: { label: "中性", className: "impact-neutral", tooltipTone: "tone-neutral" },
  bearish: { label: "偏空", className: "impact-bearish", tooltipTone: "tone-bearish" },
  event: { label: "事件", className: "impact-event", tooltipTone: "tone-event" },
};

const INDICATOR_DISPLAY_NAMES = {
  funding_rate: "FUNDING RATE",
  funding_rate_zscore: "FUNDING RATE Z-SCORE",
  basis_rate: "BASIS RATE",
  basis_rate_zscore: "BASIS RATE Z-SCORE",
  price_to_mark_deviation: "PRICE TO MARK DEVIATION",
  price_to_index_deviation: "PRICE TO INDEX DEVIATION",
  natr_14: "NATR 14",
  atr_14: "ATR 14",
  atr_expansion_warning: "ATR EXPANSION WARNING",
  btc_mvrv: "BTC MVRV",
  eth_mvrv: "ETH MVRV",
  btc_sth_mvrv: "BTC STH MVRV",
  btc_lth_mvrv: "BTC LTH MVRV",
  btc_exchange_net_position_change: "BTC EXCHANGE NET POSITION CHANGE",
  eth_exchange_net_position_change: "ETH EXCHANGE NET POSITION CHANGE",
  btc_active_addresses: "BTC ACTIVE ADDRESSES",
  eth_active_addresses: "ETH ACTIVE ADDRESSES",
  us_cpi_yoy: "US CPI YOY",
  us_core_cpi_yoy: "US CORE CPI YOY",
  us_nfp: "US NFP",
  ism_mfg_pmi: "ISM MFG PMI",
  ism_srv_pmi: "ISM SRV PMI",
  us_10y_2y_spread: "US 10Y 2Y SPREAD",
  cn_cpi_yoy: "CN CPI YOY",
  cn_ppi_yoy: "CN PPI YOY",
  cn_omo_net: "CN OMO NET",
  cn_fr007: "CN FR007",
  cn_pmi_mfg: "CN PMI MFG",
  cn_retail_sales_yoy: "CN RETAIL SALES YOY",
  cn_shibor_3m: "CN SHIBOR 3M",
  cn_10y_cgb: "CN 10Y CGB",
  cn_usdcny: "USD CNY",
  cn_mof_bond_issuance: "CN MOF BOND ISSUANCE",
};

export function byId(id) {
  return document.getElementById(id);
}

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

const SKELETON_SHIMMER_PERIOD_MS = 1600;
const revealStates = new WeakMap();

function positiveModulo(value, divisor) {
  return ((value % divisor) + divisor) % divisor;
}

/**
 * Return an inline custom-property declaration that starts a skeleton loop at
 * the current document-wide phase. Newly mounted placeholders therefore join
 * the existing rhythm instead of restarting from the first keyframe.
 */
export function skeletonPhaseStyle(
  index = 0,
  { periodMs = SKELETON_SHIMMER_PERIOD_MS, stepMs = 96 } = {},
) {
  const clock = typeof performance !== "undefined" ? performance.now() : Date.now();
  const elapsed = positiveModulo(clock + (Number(index) || 0) * stepMs, periodMs);
  return `--skeleton-delay: -${Math.round(elapsed)}ms;`;
}

function clearRevealState(container) {
  const previous = revealStates.get(container);
  if (!previous) return;
  window.clearTimeout(previous.timerId);
  previous.signal?.removeEventListener("abort", previous.abort);
  container.classList.remove("is-stagger-revealing");
  previous.items.forEach((item) => {
    item.removeAttribute("data-stagger-item");
    item.style.removeProperty("--stagger-delay");
  });
  revealStates.delete(container);
}

/**
 * Run a bounded, one-shot reveal over semantic content that has just replaced
 * a skeleton. The delay caps after six phases so long dashboards never feel
 * like a queue. Repeated calls cancel and clean up the prior reveal.
 */
export function revealStagger(
  container,
  { selector = ":scope > *", stepMs = 28, maxPhases = 6, durationMs = 180, signal } = {},
) {
  if (!(container instanceof Element)) return;
  clearRevealState(container);
  if (!container.isConnected || signal?.aborted) return;
  const items = [...container.querySelectorAll(selector)].filter((item) => item instanceof HTMLElement);
  if (!items.length) return;

  const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
  if (reducedMotion) return;

  const lastPhase = Math.max(0, maxPhases - 1);
  items.forEach((item, index) => {
    item.setAttribute("data-stagger-item", "");
    item.style.setProperty("--stagger-delay", `${Math.min(index, lastPhase) * stepMs}ms`);
  });
  void container.offsetWidth;
  container.classList.add("is-stagger-revealing");

  const timerId = window.setTimeout(
    () => clearRevealState(container),
    durationMs + lastPhase * stepMs + 80,
  );
  const abort = () => clearRevealState(container);
  revealStates.set(container, { items, timerId, signal, abort });
  signal?.addEventListener("abort", abort, { once: true });
}

const revealedContent = new WeakSet();

/** First real publication per mounted region, never every poll or quote tick.
 * An active route entrance already provides the arrival cue; do not stack it.
 * Call only after valid content replaces a placeholder, not for a task receipt.
 */
export function revealContentOnce(container, options = {}) {
  if (!(container instanceof Element) || !container.isConnected || options.signal?.aborted
    || revealedContent.has(container) || !container.querySelector(options.selector || ":scope > *")) return;
  revealedContent.add(container);
  if (!container.closest(".page-transition")) revealStagger(container, options);
}

export function clearPageReveals(root) {
  if (!root) return;
  revealedContent.delete(root);
  clearRevealState(root);
  root.querySelectorAll(".is-stagger-revealing").forEach(clearRevealState);
}

export function setRoot(content, options = {}) {
  const root = byId("page-root");
  delete root._monitoringSections;
  const bodyDataset = document.body?.dataset;
  const layout = options.layout || bodyDataset?.pageLayout || "overview";
  if (bodyDataset) bodyDataset.pageLayout = layout;
  if (root.dataset) root.dataset.layout = layout;
  // 2026-08-15: pageTransition option reuses the SPA router's .page-transition
  // class so the freshly-rendered shell fades in instead of popping in.
  // The same class is added by main.js once per SPA navigation; adding it
  // again here just retriggers the 220ms fade-in keyframe against the new
  // content. Used by btc-derivatives / gold_v5 / monitoring on
  // user-initiated re-fetches where the old page-root is dimmed first.
  if (options.pageTransition && root.classList) {
    root.classList.remove("page-transition");
    // Force reflow so the animation restarts even if the class was
    // already present in the previous render.
    void root.offsetWidth;
    root.classList.add("page-transition");
  }
  root.innerHTML = content;
  // The shell has mounted even when its renderer is still awaiting data. The
  // router can enter now; it must not wait for a slow endpoint to animate it.
  root.dispatchEvent?.(new Event("page:mounted"));
  return root;
}


// V1.5.x: SPA router skeleton. Used as the immediate content
// for #page-root when the user clicks a top-nav link, so the
// browser paints a clean "正在准备 X" placeholder within the
// same frame as the click. The actual page module's render
// function runs in the next animation frame via the SPA router's
// rAF deferral, then setRoot's again with the real content.
// Without this, the click event handler synchronously walks
// through the new page's setRoot (which is 50-300 ms of synchronous
// innerHTML) before the browser can paint anything.
export function renderNavSkeleton(pageMeta) {
  const meta = typeof pageMeta === "string" ? { title: pageMeta } : (pageMeta || {});
  const safeTitle = escapeHtml(meta.title || "页面");
  const layout = escapeHtml(meta.layout || "overview");
  return `
    <section class="editorial-skeleton nav-skeleton-card" data-layout="${layout}">
      <div class="section-head">
        <div>
          <p class="eyebrow">正在跳转</p>
          <h2>${safeTitle}</h2>
          <p class="section-summary">页面数据准备中，可稍候或手动刷新。</p>
        </div>
        <div class="knowledge-section-count">加载中</div>
      </div>
      <div class="nav-skeleton-grid">
        <div class="nav-skeleton-row nav-skeleton-row-wide" style="${skeletonPhaseStyle(0)}"></div>
        <div class="nav-skeleton-row" style="${skeletonPhaseStyle(1)}"></div>
        <div class="nav-skeleton-row" style="${skeletonPhaseStyle(2)}"></div>
        <div class="nav-skeleton-row nav-skeleton-row-short" style="${skeletonPhaseStyle(3)}"></div>
      </div>
    </section>
  `;
}

export function updatePageContext(context = {}) {
  const target = byId("app-page-context");
  if (!target) return;
  const items = [context.instrument, context.timeframe, context.status, context.updatedAt]
    .filter((item) => item !== null && item !== undefined && item !== "");
  target.innerHTML = items.map((item) => `<span>${escapeHtml(String(item))}</span>`).join("");
}

export function cardTitle(eyebrow, title, description = "") {
  return `
    <div class="section-head">
      <div>
        <p class="eyebrow">${escapeHtml(eyebrow)}</p>
        <h2>${escapeHtml(title)}</h2>
      </div>
      ${description ? `<p class="section-summary">${escapeHtml(description)}</p>` : ""}
    </div>
  `;
}

export function formatIndicatorName(raw) {
  if (!raw) return "-";
  return INDICATOR_DISPLAY_NAMES[raw] || String(raw).replaceAll("_", " ").toUpperCase();
}

export function formatNumber(value, digits = 2) {
  if (value === null || value === undefined || value === "") return "-";
  const num = Number(value);
  if (Number.isNaN(num)) return "-";
  const safeDigits = Math.max(0, Math.min(Number(digits) || 0, 2));
  return num.toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: safeDigits,
  });
}

export function formatSigned(value, digits = 2) {
  if (value === null || value === undefined || value === "") return "-";
  const num = Number(value);
  if (Number.isNaN(num)) return "-";
  return `${num > 0 ? "+" : ""}${formatNumber(num, digits)}`;
}

// UI3-SEM-001: raw magnitudes like OBV (-27,241,566,433) are unreadable in a
// hero slot. Chinese-magnitude formatting (亿/万) keeps the sign and one
// decimal — same convention as the chart-side U2 integer branch, but for
// text surfaces.
export function formatMagnitude(value, digits = 1) {
  if (value === null || value === undefined || value === "") return "-";
  const num = Number(value);
  if (!Number.isFinite(num)) return "-";
  const abs = Math.abs(num);
  if (abs >= 1e8) return `${(num / 1e8).toFixed(digits)} 亿`;
  if (abs >= 1e4) return `${(num / 1e4).toFixed(digits)} 万`;
  return num.toLocaleString("en-US", { maximumFractionDigits: 2 });
}

export function formatPercent(value, digits = 2) {
  if (value === null || value === undefined || value === "") return "-";
  const num = Number(value);
  if (Number.isNaN(num)) return "-";
  const safeDigits = Math.max(0, Math.min(Number(digits) || 0, 2));
  return `${num.toLocaleString("zh-CN", {
    minimumFractionDigits: 0,
    maximumFractionDigits: safeDigits,
  })}%`;
}

// User-facing time policy (2026-07-23):
// All user-facing timestamps on this app are Beijing time (Asia/Shanghai).
// Do NOT add a literal Beijing-time-of-day suffix (e.g. the four-Chinese-
// character phrase) or "CST" / "UTC+8" — the dashboard's default zone is
// already Beijing, so any suffix is noise. Server logs and OpenAPI
// responses stay UTC; this rule applies only to human-visible strings.
// See tests/test_timezone_label_removed.py for the regression guard.
// (The naive substring test forbids the literal phrase in source files,
// so this comment deliberately describes the rule without naming it.)
export function formatDateTime(value) {
  if (!value) return "-";
  // Strip sub-second precision so ISO strings like "2026-09-16T07:11:23.123456+00:00"
  // never leak microseconds to the DOM (design-guidelines §数字排版).
  const normalised = value instanceof Date ? value : new Date(String(value).replace(/\.\d+/, ""));
  const date = normalised;
  if (Number.isNaN(date.getTime())) return "-";
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).formatToParts(date).map((part) => [part.type, part.value]),
  );
  return `${parts.year}/${parts.month}/${parts.day} ${parts.hour}:${parts.minute}`;
}

export function formatDateOnly(value) {
  if (!value) return "-";
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return "-";
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
}

export function formatChartTime(value, includeYear = false) {
  if (!value) return "-";
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return "-";
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      ...(includeYear ? { year: "numeric" } : {}),
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).formatToParts(date).map((part) => [part.type, part.value]),
  );
  const prefix = includeYear ? `${parts.year}-` : "";
  return `${prefix}${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
}

export function compactWindowLabel(values) {
  const dates = values
    .map((item) => new Date(item))
    .filter((item) => !Number.isNaN(item.getTime()))
    .sort((a, b) => a.getTime() - b.getTime());
  if (!dates.length) return "暂无窗口";
  return `${formatDateOnly(dates[0])} - ${formatDateOnly(dates[dates.length - 1])}`;
}

export function tooltipIcon(text, tone = "", link = null) {
  const toneClass = {
    "tone-bullish": "tone-favorable",
    "tone-neutral": "tone-neutral",
    "tone-bearish": "tone-adverse",
    "tone-event": "tone-event",
  }[tone] || "tone-neutral";
  const linkMarkup = link?.href
    ? `<a class="tooltip-link" href="${escapeHtml(link.href)}">${escapeHtml(link.label || "查看百科")}</a>`
    : "";
  return `
    <span class="tooltip-anchor compact ${escapeHtml(toneClass)}" tabindex="0" aria-label="${escapeHtml(text)}">
      <span class="tooltip-icon">i</span>
      <span class="tooltip-bubble" role="tooltip">${escapeHtml(text)}${linkMarkup}</span>
    </span>
  `;
}

export function tooltipWrap(content, text, tone = "") {
  const toneClass = {
    "tone-bullish": "tone-favorable",
    "tone-neutral": "tone-neutral",
    "tone-bearish": "tone-adverse",
    "tone-event": "tone-event",
  }[tone] || "tone-neutral";
  return `
    <span class="tooltip-anchor inline ${escapeHtml(toneClass)}" tabindex="0" aria-label="${escapeHtml(text)}">
      ${content}
      <span class="tooltip-bubble" role="tooltip">${escapeHtml(text)}</span>
    </span>
  `;
}

/* ============================================================
 * §16.D — Tooltip keyboard dismissal (Escape)
 * ------------------------------------------------------------
 * Tooltip anchors already carry `tabindex="0"` and rely on CSS
 * `:focus-visible` to show the bubble (styles.css:1405-1412).
 * This helper adds Escape -> blur() so keyboard users can dismiss
 * the bubble without losing focus to the body.
 *
 * Install once per SPA navigation:
 *   bindTooltipEscape(root = document) inside `boot()` (see main.js).
 * The handler is idempotent: re-installing replaces the prior handler.
 * ============================================================ */

let _tooltipEscapeHandler = null;
let _tooltipEscapeInstalledFor = null;

export function bindTooltipEscape(root = document) {
  if (!root || root === _tooltipEscapeInstalledFor) return;
  // For a fresh root, detach from any prior installation first.
  if (_tooltipEscapeHandler && _tooltipEscapeInstalledFor) {
    _tooltipEscapeInstalledFor.removeEventListener("keydown", _tooltipEscapeHandler, true);
  }
  const handler = (event) => {
    if (event.key !== "Escape" && event.key !== "Esc") return;
    const active = document.activeElement;
    if (!active || active === document.body) return;
    const tooltipAnchor = active.closest && active.closest(".tooltip-anchor");
    if (!tooltipAnchor) return;
    // Drop focus from the tooltip anchor so :focus-visible hides the bubble.
    if (typeof tooltipAnchor.blur === "function") tooltipAnchor.blur();
  };
  root.addEventListener("keydown", handler, true);
  _tooltipEscapeHandler = handler;
  _tooltipEscapeInstalledFor = root;
}


function knowledgeTooltipSegments(term, options = {}) {
  const item = findKnowledgeTerm(term);
  if (!item) return [];
  const parts = [item.term, item.summary || item.definition].filter(Boolean);
  if (options.extra) parts.push(options.extra);
  return parts.slice(0, options.maxParts || 2);
}

export function knowledgeTooltipText(term, fallback = "", options = {}) {
  const parts = knowledgeTooltipSegments(term, options);
  if (!parts.length) return fallback;
  return parts.join(" | ");
}

export function knowledgeTooltip(term, tone = "", fallback = "", options = {}) {
  const item = findKnowledgeTerm(term);
  const text = knowledgeTooltipText(term, fallback, options);
  const link = item ? { href: `/knowledge-page#${item.id}`, label: "查看百科" } : null;
  return text ? tooltipIcon(text, tone, link) : "";
}

export function knowledgeTooltipWrap(content, term, tone = "", fallback = "", options = {}) {
  const text = knowledgeTooltipText(term, fallback, options);
  return text ? tooltipWrap(content, text, tone) : content;
}

export function impactChip(kind, tooltip = "", customLabel = "") {
  const meta = IMPACT_META[kind] || IMPACT_META.neutral;
  return `
    <span class="impact-chip ${meta.className}">
      ${escapeHtml(customLabel || meta.label)}
      ${tooltip ? tooltipIcon(tooltip, meta.tooltipTone) : ""}
    </span>
  `;
}

export function statusChip(text, className = "chip-neutral") {
  return `<span class="status-chip ${className}">${escapeHtml(text)}</span>`;
}

export function statusBanner(message, tone = "neutral") {
  if (!message) return "";
  return `<div class="status-banner status-${escapeHtml(tone)}">${escapeHtml(message)}</div>`;
}

// Animation constants for status bar enter/exit. 200ms matches the project's
// --motion-fast drawer pace; the easing curve is the same --ease-out used by
// dropdowns and panels so motion feels consistent across the terminal.
const STATUSBAR_DUR = 200;
const STATUSBAR_EASING = "cubic-bezier(0.22, 0.61, 0.36, 1)";

// Animate a status bar in (visible=true) or out (visible=false) using WAAPI.
//  - mode "block"  : height + opacity slide (for banner-style bars)
//  - mode "chip"   : max-width + padding-inline + opacity collapse (for flex-row chips)
// Honours prefers-reduced-motion (instant toggle) and supports AbortSignal.
//
// Rapid-toggle safety: a generation counter ensures that only the LATEST request's
// final state is applied. If an exit animation completes after a newer enter was
// requested, its no-op onfinish is ignored (gen mismatch), so the element ends up
// in the state matching the most recent call — no stuck-visible chips.
export function animateStatusbar(el, visible, { mode = "block", signal } = {}) {
  if (!el) return;
  // If already at target state with no animation in flight, skip
  if (el._statusbarTarget === visible && !el._statusbarAnim) return;
  // Cancel any in-flight animation before starting a new one
  if (el._statusbarAnim) { el._statusbarAnim.cancel(); el._statusbarAnim = null; }
  // Record this request as the latest target
  const gen = (el._statusbarGen || 0) + 1;
  el._statusbarGen = gen;
  el._statusbarTarget = visible;
  // Reduced motion: instant toggle, no animation
  if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
    el.hidden = !visible;
    el.style.height = "";
    el.style.maxWidth = "";
    return;
  }
  const cleanup = () => { el.style.overflow = ""; el._statusbarAnim = null; };
  el.style.overflow = "hidden";
  if (visible) {
    // ENTER: unhide, measure natural size, animate from collapsed → natural.
    el.hidden = false;
    const h = el.scrollHeight;
    const w = mode === "chip" ? el.scrollWidth : null;
    const keyframe = mode === "chip"
      ? [{ maxWidth: "0px", paddingInline: "0px", opacity: "0" },
         { maxWidth: `${w}px`, paddingInline: "12px", opacity: "1" }]
      : [{ height: "0px", opacity: "0" },
         { height: `${h}px`, opacity: "1" }];
    el._statusbarAnim = el.animate(keyframe, { duration: STATUSBAR_DUR, easing: STATUSBAR_EASING });
    el._statusbarAnim.onfinish = () => {
      // Only clear styles if no newer request superseded this one
      if (el._statusbarGen !== gen) return;
      el.style.height = "";
      el.style.maxWidth = "";
      cleanup();
    };
  } else {
    // EXIT: animate from natural → collapsed, then set hidden (if still the latest)
    const h = el.scrollHeight;
    const w = mode === "chip" ? el.scrollWidth : null;
    const keyframe = mode === "chip"
      ? [{ maxWidth: `${w}px`, paddingInline: "12px", opacity: "1" },
         { maxWidth: "0px", paddingInline: "0px", opacity: "0" }]
      : [{ height: `${h}px`, opacity: "1" },
         { height: "0px", opacity: "0" }];
    el._statusbarAnim = el.animate(keyframe, { duration: STATUSBAR_DUR, easing: STATUSBAR_EASING });
    el._statusbarAnim.onfinish = () => {
      // Only hide if no newer request superseded this exit
      if (el._statusbarGen !== gen) return;
      el.hidden = true;
      el.style.height = "";
      el.style.maxWidth = "";
      cleanup();
    };
  }
  if (signal) signal.addEventListener("abort", () => { el._statusbarAnim?.cancel(); }, { once: true });
}

// Unified ready-state rule for page status bars: hide the bar when data is
// fully ready (tone "success", or "neutral" with available===true); show it
// during loading / warning / error. Uses animateStatusbar so the transition
// is a smooth height/opacity slide instead of an abrupt collapse.
export function syncStatusbarReadyState(el, tone = "neutral", available = true, { mode = "block", signal } = {}) {
  if (!el) return;
  const shouldShow = !(tone === "success" || (available && tone === "neutral"));
  animateStatusbar(el, shouldShow, { mode, signal });
}

// 2026-07-23: the btc-derivatives page calls this after setRoot() to
// replace knowledge-tooltip placeholders with real tooltips. The
// knowledge.js page module has its own hydration path; for non-knowledge
// pages the placeholders stay as static <span> elements (acceptable for
// the dashboard's chart cards which never had dynamic tooltips wired).
// Stub returns immediately so the import is satisfied without forcing a
// knowledge-module dependency on every page.
export async function hydrateKnowledgeTooltips(_root) {
  return;
}

export function loadingState(message = "正在读取缓存") {
  return `
    <div class="data-state data-state-loading">
      <strong>${escapeHtml(message)}</strong>
      <div class="shimmer-bar" style="${skeletonPhaseStyle()}" aria-hidden="true"></div>
    </div>
  `;
}

// 2026-08-11: chart skeleton placeholder — mimics chart axes + candles.
// 2026-08-14: each candle/span carries .loading-pulse so the unified
// skeletonShimmer (styles.css) provides the breathing animation.
// 2026-08-17: default reduced 24 → 12 candles. Each skeleton drives one
// .loading-pulse per candle + 5 axis ticks, so 12 candles yields 17
// simultaneously-animating nodes (down from 29). When multiple chart
// skeletons are mounted at once (e.g., the analysis page's six chart-wraps
// during a symbol/timeframe switch), this cuts animated nodes from
// 6×29=174 to 6×17=102 — a ~40% reduction in compositor work. Visual
// fidelity is preserved because the skeleton is decorative — fewer bars
// still reads as "chart-shaped placeholder".
export function chartSkeleton(candleCount = 12) {
  let candles = "";
  for (let i = 0; i < candleCount; i++) {
    candles += `<div class="chart-skeleton-candle loading-pulse" style="${skeletonPhaseStyle(-i, { periodMs: 2400, stepMs: 70 })}"></div>`;
  }
  const axis = Array.from(
    { length: 5 },
    (_, index) => `<span class="loading-pulse" style="${skeletonPhaseStyle(index, { stepMs: 120 })}"></span>`,
  ).join("");
  return `
    <div class="chart-skeleton" role="status" aria-label="图表加载中">
      <div class="chart-skeleton-grid">${candles}</div>
      <div class="chart-skeleton-axis">${axis}</div>
    </div>
  `;
}

export function emptyState(message = "暂无数据") {
  return `<div class="data-state data-state-empty">${escapeHtml(message)}</div>`;
}

export function errorState(message = "拉取失败，可手动重试") {
  return `<div class="data-state data-state-error">${escapeHtml(message)}</div>`;
}

export function degradedState(title, detail = "", retrySeconds = 30) {
  return `
    <section class="strategy-degraded-banner">
      <div class="degraded-icon">⚠</div>
      <div>
        <h3>${escapeHtml(title)}</h3>
        <p>${escapeHtml(detail)}</p>
        <small>已自动触发后台预热，预计 ${retrySeconds} 秒后自动更新。</small>
      </div>
    </section>
  `;
}

export function metricCard(label, value, subLabel = "") {
  return `
    <article class="card metric">
      <span>${escapeHtml(label)}</span>
      <strong>${escapeHtml(String(value))}</strong>
      ${subLabel ? `<small class="metric-footnote">${escapeHtml(subLabel)}</small>` : ""}
    </article>
  `;
}

export function observationValue(value) {
  if (value === null || value === undefined) return "-";
  const num = Number(value);
  if (!Number.isNaN(num)) {
    return Math.abs(num) >= 1000 ? formatNumber(num, 0) : formatNumber(num, 2);
  }
  return String(value);
}

export function tableEmptyRow(colspan, text = "暂无数据") {
  return `<tr><td colspan="${colspan}" class="empty-row">${escapeHtml(text)}</td></tr>`;
}

export function dataFreshnessHint(updatedAt, status, cacheStatus) {
  if (!updatedAt && !cacheStatus) return "";
  const ageMs = updatedAt ? Date.now() - new Date(updatedAt).getTime() : NaN;
  const ageSeconds = Number.isFinite(ageMs) && ageMs >= 0 ? ageMs / 1000 : null;
  let hint = "";
  if (cacheStatus === "stale") {
    // 源方已声明这是缓存数据；按 24h 边界区分 cached / expired 档措辞。
    const state = ageSeconds !== null && ageSeconds > EXPIRED_AFTER_SECONDS ? "expired" : "cached";
    hint = freshnessLabel({ state, ageSeconds });
  } else if (cacheStatus === "live") {
    hint = freshnessLabel({ state: "fresh", ageSeconds });
  } else if (status === "error") {
    hint = freshnessLabel({ state: "error" });
  } else {
    hint = formatDateTime(updatedAt);
  }
  return `<span class="freshness-hint">${escapeHtml(hint)}</span>`;
}

/* ============================================================
 * §16.B — Unified <Chip> & <Button> components
 * ------------------------------------------------------------
 * Add-only: this block does NOT delete or rename any existing
 * chip/button variant. Existing callers (`impactChip`, `statusChip`,
 * `<button class="primary-button">` etc.) keep working unchanged.
 *
 * Audit reference: source/docs/UI_UX_AUDIT_2026-07-31.md §16.B
 * ============================================================ */

const CHIP_TONE_CLASS = {
  bull: "chip-bull",
  bear: "chip-bear",
  neutral: "chip-neutral",
  warning: "chip-warning",
  danger: "chip-danger",
  info: "chip-info",
  success: "chip-success",
  event: "chip-event",
};

const CHIP_VARIANT_CLASS = {
  solid: "chip-solid",
  soft: "chip-soft",
  outline: "chip-outline",
};

const TONE_KEYS = Object.keys(CHIP_TONE_CLASS);

/**
 * mountChip — semantic-tone chip component.
 *
 *   tone ∈ { bull, bear, neutral, warning, danger, info, success, event }
 *   variant ∈ { solid, soft, outline }                  (default: soft)
 *   icon ∈ string | null                                (optional leading glyph)
 *   text ∈ string                                       (required, HTML-escaped)
 *
 * Returns HTML string. Example:
 *   mountChip({ tone: "bull", variant: "solid", text: "看涨" })
 *   → '<span class="chip chip-bull chip-solid">看涨</span>'
 */
export function mountChip({ tone = "neutral", variant = "soft", icon = null, text = "" } = {}) {
  const toneKey = TONE_KEYS.includes(tone) ? tone : "neutral";
  const variantKey = Object.prototype.hasOwnProperty.call(CHIP_VARIANT_CLASS, variant) ? variant : "soft";
  const toneClass = CHIP_TONE_CLASS[toneKey];
  const variantClass = CHIP_VARIANT_CLASS[variantKey];
  const iconPart = icon ? `<span class="chip-icon" aria-hidden="true">${escapeHtml(icon)}</span>` : "";
  return `<span class="chip ${toneClass} ${variantClass}">${iconPart}${escapeHtml(text)}</span>`;
}

const BUTTON_VARIANT_CLASS = {
  primary: "btn-primary",
  secondary: "btn-secondary",
  ghost: "btn-ghost",
  danger: "btn-danger",
  tab: "btn-tab",
};

const BUTTON_SIZE_CLASS = {
  sm: "btn-sm",
  md: "btn-md",
  lg: "btn-lg",
};

/**
 * mountButton — unified button component.
 *
 *   variant ∈ { primary, secondary, ghost, danger, tab }  (default: primary)
 *   size    ∈ { sm, md, lg }                             (default: md)
 *   iconLeft / iconRight ∈ string | null                 (optional glyph, HTML-escaped)
 *   text    ∈ string                                     (required)
 *   attrs   ∈ Record<string,string>                      (additional HTML attrs, e.g. id / data-* / type)
 *
 * Returns HTML string. Example:
 *   mountButton({ variant: "secondary", iconLeft: "↻", text: "刷新", attrs: { id: "x-refresh" } })
 *   → '<button type="button" id="x-refresh" class="btn btn-secondary btn-md"><span class="btn-icon" aria-hidden="true">↻</span>刷新</button>'
 */
export function mountButton({
  variant = "primary",
  size = "md",
  iconLeft = null,
  iconRight = null,
  text = "",
  attrs = {},
  type = "button",
} = {}) {
  const variantKey = Object.prototype.hasOwnProperty.call(BUTTON_VARIANT_CLASS, variant) ? variant : "primary";
  const sizeKey = Object.prototype.hasOwnProperty.call(BUTTON_SIZE_CLASS, size) ? size : "md";
  const safeText = escapeHtml(text || "");
  const left = iconLeft ? `<span class="btn-icon" aria-hidden="true">${escapeHtml(iconLeft)}</span>` : "";
  const right = iconRight ? `<span class="btn-icon" aria-hidden="true">${escapeHtml(iconRight)}</span>` : "";
  // Build attribute string from attrs (caller-controlled, must be safe strings).
  const attrParts = [`type="${escapeHtml(type)}"`, `class="btn ${BUTTON_VARIANT_CLASS[variantKey]} ${BUTTON_SIZE_CLASS[sizeKey]}"`];
  for (const [k, v] of Object.entries(attrs || {})) {
    if (typeof v !== "string" && typeof v !== "number") continue;
    attrParts.push(`${escapeHtml(k)}="${escapeHtml(String(v))}"`);
  }
  return `<button ${attrParts.join(" ")}>${left}${safeText}${right}</button>`;
}
