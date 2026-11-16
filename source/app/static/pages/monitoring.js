import { api } from "../core/api.js";
import { mountResearchDivergence } from "../ui/researchDivergence.js";
let researchDivergence = null;
import {
  escapeHtml,
  formatDateOnly,
  formatNumber,
  setRoot,
  revealContentOnce,
  statusBanner,
  updatePageContext,
} from "../core/dom.js";
import { scheduleIdlePrecompute, waitForAbortableDelay, waitForPrecomputeTask } from "../core/precompute.js";
import { judgementMeta } from "../core/judgement.js";
import { rangeStateLabel, rangeStateTone } from "../core/rangeState.js";
import { mountPageGuide } from "../ui/pageGuideFab.js";
import { renderDisclosureToggle, setDisclosureState } from "../ui/disclosure.js";
import { animateStateChange, animateValueChange } from "../ui/semanticMotion.js?v=operator-core-1";

let activeController = null;
let refreshInFlight = false;
let pageController = null;
const boundRefreshButtons = new WeakSet();
let lastRenderedBundle = null;
let previousMetricValues = new Map();
const metricRegistry = new Map();
const queuedKeys = new Set();
const settledMonitoringTasks = new Set();
const macroGroupCollapsed = new Map();
let macroGroupOrder = [];

const DASH = "-";
const MONITORING_TECH_INSTRUMENT_ID = "btc-usdt-perp";
const MONITORING_TECH_TIMEFRAME = "1d";
const MONITORING_SNAPSHOT_STORAGE_KEY = "monitoring.dashboard.lastSnapshot.macro-trust-v1";

function metricId(...parts) {
  return parts
    .filter(Boolean)
    .map((part) => normalizeKey(part).replace(/[^a-z0-9\u4e00-\u9fff_-]+/g, "-"))
    .join(":");
}

function actualMacroScore(macro) {
  const raw = macro?.total_score ?? macro?.score;
  return raw === null || raw === undefined || raw === "" ? null : numeric(raw);
}

function actualMacroRegime(macro) {
  const raw = macro?.score_band || macro?.regime_label_cn || macro?.operation_bias || macro?.direction_label;
  return raw === null || raw === undefined || raw === "" ? null : readableText(raw, "");
}

function monitoringMarketTone(raw) {
  const meta = macroBiasMeta(raw);
  if (meta.className.includes("bullish")) return "bullish";
  if (meta.className.includes("bearish")) return "bearish";
  return "neutral";
}

// Stable metric keys support value-change feedback without making read-only
// cards selectable or coupling the dashboard to an Inspector.
function metricAttrs(id, value, state) {
  metricRegistry.set(id, { value, state });
  return `data-monitoring-metric="${escapeHtml(id)}"`;
}
// The FOMC event-window observation remains part of macro scoring and the
// terminal summary. It is intentionally omitted from the detailed indicator
// ledger because that layer contains only one item and duplicates the event
// signal already surfaced elsewhere on this page.
const HIDDEN_MACRO_DISPLAY_LAYERS = new Set(["events", "event_window", "事件窗口"]);

const INVALID_TEXT_VALUES = new Set([
  "",
  "-",
  "unavailable",
  "source_error",
  "source_unavailable",
  "pending",
  "pending_release",
  "placeholder",
  "missing",
  "none",
  "null",
  "nan",
  "suspect_zero",
  "unavailable_placeholder",
]);

const MOJIBAKE_CODES = [0xfffd, 0x934b, 0x7039, 0x93c6, 0x951f, 0x9225];
const MOJIBAKE_PATTERN = new RegExp(
  `[${MOJIBAKE_CODES.map((code) => `\\u${code.toString(16).padStart(4, "0")}`).join("")}]`,
);

const LAYER_LABELS = {
  policy: "利率与政策",
  rates_policy: "利率与政策",
  inflation: "通胀与价格",
  inflation_price: "通胀与价格",
  growth: "增长与就业",
  growth_jobs: "增长与就业",
  liquidity: "流动性与信用",
  liquidity_credit: "流动性与信用",
  cross_asset: "跨资产确认",
  events: "事件窗口",
  event_window: "事件窗口",
};

const EYEBROW_LABELS = {
  rates_policy: "RATES & POLICY",
  inflation: "INFLATION & PRICES",
  growth: "GROWTH & EMPLOYMENT",
  liquidity: "LIQUIDITY & CREDIT",
  cross_asset: "CROSS ASSET",
  events: "EVENT WINDOW",
  macro: "MACRO LAYER",
};

const MACRO_DISPLAY_LABELS = {
  effr: "EFFR 美国有效联邦基金利率",
  sofr: "SOFR 隔夜融资利率",
  sofr_rate: "SOFR 隔夜融资利率",
  us03m_yield: "US3M 美国3个月国债收益率",
  us3m_yield: "US3M 美国3个月国债收益率",
  us02y_yield: "US2Y 美国2年期国债收益率",
  us2y_yield: "US2Y 美国2年期国债收益率",
  us10y_yield: "US10Y 美国10年期国债收益率",
  us30y_yield: "US30Y 美国30年期国债收益率",
  us10y_2y_spread: "US10Y-2Y 美债10Y-2Y利差",
  us10y_3m_spread: "US10Y-3M 美债10Y-3M利差",
  cpi_yoy: "US CPI 美国CPI同比",
  cpi_mom: "US CPI 美国CPI环比",
  core_cpi_yoy: "US Core CPI 美国核心CPI同比",
  core_cpi_mom: "US Core CPI 美国核心CPI环比",
  pce_yoy: "US PCE 美国PCE同比",
  core_pce_yoy: "US Core PCE 美国核心PCE同比",
  nfp: "US NFP 美国非农就业",
  unemployment_rate: "美国失业率",
  wti: "WTI原油",
  brent: "Brent原油",
  vix: "VIX波动率",
  dxy: "DXY美元指数",
  ig_spread: "IG SPREAD 投资级信用利差",
};

const TECHNICAL_LABELS = {
  ema_20: "EMA 20",
  ema_50: "EMA 50",
  ema_200: "EMA 200",
  rsi_14: "RSI 14",
  macd_hist: "MACD 柱状值",
  atr_14: "ATR 14",
  natr_14: "NATR 14",
  bbands_width: "BOLL 宽度",
  percent_b: "Percent B",
  adx_14: "ADX 14",
  plus_di: "+DI",
  minus_di: "-DI",
  obv: "OBV",
  kdj_j: "KDJ J",
  cci_20: "CCI 20",
  volume: "成交量",
  vwap_50: "VWAP 50",
  vwap_100: "VWAP 100",
  vwap_spread_pct: "VWAP 价差",
  vwap_slope_10: "VWAP 斜率",
};

function cleanText(value, fallback = DASH) {
  if (value === null || value === undefined || value === "") return fallback;
  return String(value);
}

function looksMojibake(value) {
  return MOJIBAKE_PATTERN.test(String(value || ""));
}

function readableText(value, fallback = DASH) {
  const text = cleanText(value, fallback);
  return looksMojibake(text) ? fallback : text;
}

function numeric(value) {
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

function normalizeKey(value) {
  return String(value ?? "")
    .trim()
    .toLowerCase()
    .replaceAll("-", "_")
    .replaceAll(" ", "_");
}

function chip(label, className = "chip-neutral") {
  return `<span class="status-chip ${className}">${escapeHtml(label)}</span>`;
}

function unifiedSignalMeta(kind) {
  const meta = {
    strong_bullish: { label: "强偏多", className: "chip-bullish", hint: "强偏多影响。" },
    bullish: { label: "偏多", className: "chip-bullish", hint: "偏多影响。" },
    soft_bullish: { label: "中性偏多", className: "chip-bullish-soft", hint: "中性偏多影响。" },
    neutral: { label: "中性", className: "chip-neutral", hint: "中性影响。" },
    soft_bearish: { label: "中性偏空", className: "chip-bearish-soft", hint: "中性偏空影响。" },
    bearish: { label: "偏空", className: "chip-bearish", hint: "偏空影响。" },
    strong_bearish: { label: "强偏空", className: "chip-bearish", hint: "强偏空影响。" },
    volatility: { label: "波动环境", className: "chip-warning", hint: "波动环境，方向需等待确认。" },
  };
  return meta[kind] || meta.neutral;
}

function signalMeta(raw) {
  const key = normalizeKey(raw);
  if (["strong_bullish", "strong_long", "强偏多"].includes(key)) {
    return unifiedSignalMeta("strong_bullish");
  }
  if (["bullish", "positive", "long", "upside", "看多", "偏多"].includes(key)) {
    return unifiedSignalMeta("bullish");
  }
  if (
    ["soft_bullish", "mild_bullish", "weak_bullish", "neutral_bullish", "positive_hist", "developing_trend", "strengthening", "strong", "偏强", "中性偏多"].includes(key)
  ) {
    return unifiedSignalMeta("soft_bullish");
  }
  if (["strong_bearish", "strong_short", "强偏空"].includes(key)) {
    return unifiedSignalMeta("strong_bearish");
  }
  if (["bearish", "negative", "short", "downside", "看空", "偏空"].includes(key)) {
    return unifiedSignalMeta("bearish");
  }
  if (["soft_bearish", "mild_bearish", "weak_bearish", "neutral_bearish", "negative_hist", "weakening", "weak", "偏弱", "中性偏空"].includes(key)) {
    return unifiedSignalMeta("soft_bearish");
  }
  if (["volatile", "high_volatility", "risk", "compressed", "event", "execution_risk", "波动", "波动环境"].includes(key)) {
    return unifiedSignalMeta("volatility");
  }
  return unifiedSignalMeta("neutral");
}

function impactLabel(raw) {
  const key = normalizeKey(raw);
  if (["bearish", "short", "downside", "偏空", "看空"].includes(key)) return "偏空";
  if (["mild_bearish", "soft_bearish", "weak_bearish", "neutral_bearish", "偏弱", "中性偏空"].includes(key)) return "温和偏空";
  if (["bullish", "long", "upside", "偏多", "看多"].includes(key)) return "偏多";
  if (["mild_bullish", "soft_bullish", "weak_bullish", "neutral_bullish", "偏强", "中性偏多"].includes(key)) return "温和偏多";
  if (["execution_risk", "risk", "event", "warning", "volatile", "high_volatility"].includes(key)) return "执行风险";
  if (["unknown", "missing", "pending", "low_confidence", "待确认", "数据不足"].includes(key)) return "待确认";
  return "中性";
}

function macroBiasMeta(raw) {
  const key = normalizeKey(raw);
  if (["strong_bullish", "risk_on_strong", "强偏多"].includes(key)) {
    return unifiedSignalMeta("strong_bullish");
  }
  if (["bullish", "positive", "risk_on", "easing", "看多", "偏多"].includes(key)) {
    return unifiedSignalMeta("bullish");
  }
  if (["cooling", "falling", "down", "downside", "risk_easing", "风险缓和", "中性偏多"].includes(key)) {
    return unifiedSignalMeta("soft_bullish");
  }
  if (["strong_bearish", "risk_off_strong", "强偏空"].includes(key)) {
    return unifiedSignalMeta("strong_bearish");
  }
  if (["bearish", "negative", "risk_off", "tight", "看空", "偏空"].includes(key)) {
    return unifiedSignalMeta("bearish");
  }
  if (["rising", "up", "upside", "steepening", "risk_rising", "风险升温", "中性偏空"].includes(key)) {
    return unifiedSignalMeta("soft_bearish");
  }
  if (["inactive", "not_triggered", "event_wait", "未触发"].includes(key)) {
    return unifiedSignalMeta("neutral");
  }
  if (["volatile", "high_volatility", "event", "波动环境"].includes(key)) {
    return unifiedSignalMeta("volatility");
  }
  return unifiedSignalMeta("neutral");
}

function normalizeUnit(unit) {
  return String(unit || "")
    .trim()
    .toLowerCase()
    .replaceAll("_", " ")
    .replaceAll("-", " ");
}

function macroUnitSuffix(unit) {
  const normalized = normalizeUnit(unit);
  if (!normalized) return "";
  if (normalized === "%") return "%";
  if (normalized === "pp" || normalized === "percentage point" || normalized === "percentage points") {
    return "pp";
  }
  if (["usd billion", "billion usd", "billion_usd"].includes(normalized)) {
    return "B USD";
  }
  if (["usd million", "million usd", "million_usd"].includes(normalized)) {
    return "M USD";
  }
  if (["usd", "dollar", "dollars"].includes(normalized)) return "美元";
  if (["usd/bbl", "usd bbl", "usd per barrel", "dollar per barrel"].includes(normalized)) {
    return "美元/桶";
  }
  if (["thousand persons", "thousand people", "thousands persons"].includes(normalized)) {
    return "千人";
  }
  if (["persons", "people"].includes(normalized)) return "人";
  if (normalized === "index" || normalized === "ratio") return "";
  return unit ? ` ${unit}` : "";
}

function macroDisplayValue(item) {
  const rawText = cleanText(item?.value_text, "");
  // value_num may be null/undefined/"" when the DB has no numeric
  // observation yet (e.g. BLS only publishes monthly). Treat those as
  // "no numeric" and fall through to the text / DASH branch.
  // ``numeric(null)`` returns 0 because ``Number(null) === 0``, so we
  // explicitly gate on the raw value first.
  const rawValue = item?.value_num;
  const rawNum = (rawValue === null || rawValue === undefined || rawValue === "")
    ? null
    : numeric(rawValue);
  const unit = cleanText(item?.unit, "").trim();
  if (rawNum !== null) {
    const value = formatNumber(rawNum, 2);
    return `${value}${macroUnitSuffix(unit)}`;
  }
  if (rawText && !INVALID_TEXT_VALUES.has(normalizeKey(rawText))) return readableText(rawText);
  return DASH;
}

function validMacroIndicator(item) {
  const rawText = normalizeKey(item?.value_text);
  const rawValue = item?.value_num;
  // Same null/empty guard as ``macroDisplayValue``: literal null or
  // empty string means "no observation yet" and must not be coerced
  // to 0 by ``Number(null)``.
  const hasNumeric = (rawValue !== null && rawValue !== undefined && rawValue !== "")
    && numeric(rawValue) !== null;
  const hasIndicatorValue = hasNumeric
    || (rawText && !INVALID_TEXT_VALUES.has(rawText));
  if (!hasIndicatorValue) return false;
  const status = normalizeKey(item?.status);
  if (["source_error", "unavailable", "unavailable_placeholder", "placeholder", "missing", "suspect_zero"].includes(status)) {
    return false;
  }
  return true;
}

function macroTitle(item) {
  const key = normalizeKey(item?.indicator_key || item?.key);
  return readableText(
    item?.display_label || item?.label || item?.name_cn || item?.name || MACRO_DISPLAY_LABELS[key] || key,
    "宏观指标",
  );
}

function macroScore(macro) {
  return numeric(macro?.total_score) ?? numeric(macro?.score);
}

function macroCompleteness(macro) {
  const value =
    macro?.data_completeness?.percent ??
    macro?.data_completeness?.score ??
    macro?.data_completeness?.overall ??
    macro?.data_completeness_pct ??
    0;
  const num = numeric(value) ?? 0;
  return num <= 1 ? num * 100 : num;
}

function macroBiasLabel(macro) {
  return readableText(
    macro?.score_band || macro?.regime_label_cn || macro?.operation_bias || macro?.direction_label,
    "宏观方向待评估",
  );
}

function getMacroIndicators(macro) {
  if (!macro) return [];
  if (Array.isArray(macro.indicators)) return macro.indicators;
  if (macro.indicators && typeof macro.indicators === "object") {
    return Object.values(macro.indicators);
  }
  if (Array.isArray(macro.layers)) {
    return macro.layers.flatMap((layer) =>
      (layer.indicators || []).map((item) => ({
        ...item,
        layer_key: item.layer_key || layer.layer_key,
        layer_label: item.layer_label || layer.label_cn,
      })),
    );
  }
  return [];
}

function getMacroLayers(macro) {
  if (Array.isArray(macro?.layers) && macro.layers.length) return macro.layers;
  const contributions = macro?.layer_contributions || {};
  return Object.entries(contributions).map(([key, score]) => ({
    layer_key: key,
    label_cn: LAYER_LABELS[key] || key,
    score,
    effective_count: 0,
    total_count: 0,
  }));
}

function getTechnicalItems(data) {
  const items = data?.technical_observations || data?.data?.technical_observations || [];
  return Array.isArray(items)
    ? items.map((item) => ({
        key: normalizeKey(item.indicator_key || item.key || item.name),
        label: readableText(
          item.label || item.name || TECHNICAL_LABELS[normalizeKey(item.indicator_key || item.key)],
          "技术指标",
        ),
        value: item.value_num ?? item.value ?? item.latest_value ?? item.value_text,
        signal: item.signal_state || item.state || item.status || item.value_json?.signal,
        hint: item.summary || item.message || item.value_json?.hint,
        comment: item.comment || "",
        formula: item.formula || "",
        rule: item.rule || "",
        signal_label: item.signal_label || "",
        tone: item.tone || "",
        judgement: item.indicator_judgement || {},
      }))
    : [];
}

function getMacroPayload(data) {
  return data?.macro_overview || data?.data?.macro_overview || data?.macro || null;
}

function getTerminalSummary(data) {
  return data?.terminal_summary || data?.data?.terminal_summary || null;
}

const RETAINED_SNAPSHOT_MESSAGE = "新快照尚未就绪，显示上次数据。";

function hasUsableMacro(macro) {
  if (!macro || typeof macro !== "object" || ["unavailable", "missing", "error"].includes(macro.status) || macro.regime_key === "unavailable") return false;
  return actualMacroScore(macro) !== null || getMacroIndicators(macro).some(validMacroIndicator);
}

function hasUsableMonitoringData(bundle) {
  if (!bundle || typeof bundle !== "object") return false;
  if (hasUsableMacro(getMacroPayload(bundle))) return true;
  const observations = bundle.technical_observations || bundle.data?.technical_observations;
  if (Array.isArray(observations) && observations.some((item) => {
    if (["source_error", "unavailable", "missing"].includes(normalizeKey(item?.signal_state || item?.status))) return false;
    const value = item?.value_num;
    if (value !== null && value !== undefined && String(value).trim() !== "" && numeric(value) !== null) return true;
    const text = normalizeKey(item?.value_text);
    return Boolean(text && !INVALID_TEXT_VALUES.has(text));
  })) return true;
  if (Array.isArray(bundle.alert_events) && bundle.alert_events.some((item) => item?.alert_event_id && item?.title)) return true;
  return Array.isArray(bundle.cross_asset) && bundle.cross_asset.some((item) =>
    item?.instrument_id && item?.price !== null && item?.price !== undefined
    && String(item.price).trim() !== "" && numeric(item.price) !== null);
}

function retainMonitoringBundle(bundle) {
  if (hasUsableMonitoringData(bundle) || !hasUsableMonitoringData(lastRenderedBundle)) return bundle || {};
  const { instrumentId, timeframe } = currentSelection();
  if ((lastRenderedBundle.instrument_id && lastRenderedBundle.instrument_id !== instrumentId)
      || (lastRenderedBundle.timeframe && lastRenderedBundle.timeframe !== timeframe)) return bundle || {};
  return {
    ...lastRenderedBundle,
    status: "stale",
    cache_state: "stale",
    freshness_state: lastRenderedBundle.freshness_state === "expired" ? "expired" : "usable_stale",
    status_message: RETAINED_SNAPSHOT_MESSAGE,
    __retainedMonitoring: true,
    refresh_enqueued: Boolean(bundle?.refresh_enqueued),
    refresh_task_key: bundle?.refresh_task_key || null,
  };
}

function mergeMacroIntoBundle(bundle, macro) {
  if (bundle?.__retainedMonitoring) return bundle;
  if (!hasUsableMacro(macro) && hasUsableMacro(getMacroPayload(bundle))) {
    return { ...bundle, status: "stale", cache_state: "stale", status_message: RETAINED_SNAPSHOT_MESSAGE, __retainedMonitoring: true };
  }
  if (macro) {
    return { ...(bundle || {}), macro_overview: macro };
  }
  return bundle || {};
}

function readStoredMonitoringBundle(instrumentId, timeframe) {
  try {
    const raw = window.sessionStorage?.getItem(MONITORING_SNAPSHOT_STORAGE_KEY);
    if (!raw) return null;
    const stored = JSON.parse(raw);
    if (stored?.instrumentId !== instrumentId || stored?.timeframe !== timeframe) return null;
    if (!stored?.bundle || typeof stored.bundle !== "object") return null;
    return stored.bundle;
  } catch (error) {
    console.warn("monitoring stored snapshot unavailable", error);
    return null;
  }
}

function rememberMonitoringBundle(bundle, instrumentId, timeframe) {
  if (!hasUsableMonitoringData(bundle)) return;
  try {
    window.sessionStorage?.setItem(
      MONITORING_SNAPSHOT_STORAGE_KEY,
      JSON.stringify({
        instrumentId,
        timeframe,
        savedAt: Date.now(),
        bundle,
      }),
    );
  } catch (error) {
    console.warn("monitoring stored snapshot write failed", error);
  }
}

function currentSelection() {
  return {
    instrumentId: MONITORING_TECH_INSTRUMENT_ID,
    timeframe: MONITORING_TECH_TIMEFRAME,
  };
}

function renderShellFallback(message, pending = false) {
  const coldPlaceholder = '<div class="monitoring-cold-placeholder" aria-hidden="true"><span></span><span></span><span></span></div>';
  const macroGridPlaceholder = `
    <article class="card macro-indicator-group is-cold" aria-hidden="true">
      <div class="section-head">
        <div>
          <p class="eyebrow">MACRO LAYER</p>
          <h3>宏观分组</h3>
        </div>
      </div>
      <div class="macro-group-cards">
        <div class="monitoring-cold-placeholder"><span></span><span></span><span></span></div>
        <div class="monitoring-cold-placeholder"><span></span><span></span><span></span></div>
        <div class="monitoring-cold-placeholder"><span></span><span></span><span></span></div>
        <div class="monitoring-cold-placeholder"><span></span><span></span><span></span></div>
        <div class="monitoring-cold-placeholder"><span></span><span></span><span></span></div>
        <div class="monitoring-cold-placeholder"><span></span><span></span><span></span></div>
        <div class="monitoring-cold-placeholder"><span></span><span></span><span></span></div>
        <div class="monitoring-cold-placeholder"><span></span><span></span><span></span></div>
      </div>
    </article>
    <article class="card macro-indicator-group is-collapsed is-cold" aria-hidden="true">
      <div class="monitoring-cold-placeholder"><span></span><span></span></div>
    </article>
    <article class="card macro-indicator-group is-collapsed is-cold" aria-hidden="true">
      <div class="monitoring-cold-placeholder"><span></span><span></span></div>
    </article>
    <article class="card macro-indicator-group is-collapsed is-cold" aria-hidden="true">
      <div class="monitoring-cold-placeholder"><span></span><span></span></div>
    </article>
  `;
  return `
    <div class="monitoring-workbench-layout">
      <div class="monitoring-primary">
        <section class="monitoring-surface monitoring-summary-surface">
          <div class="monitoring-snapshot-grid monitoring-snapshot-grid-full">
            <div id="monitoring-macro-panel">
              ${pending ? coldPlaceholder : ''}
            </div>
            <div id="monitoring-terminal-summary">
              <div class="monitoring-cold-content">
              <p class="section-summary">${pending ? '<span class="monitoring-cold-spinner" aria-hidden="true"></span> ' : ''}${escapeHtml(message)}</p>
              ${pending ? '<div class="monitoring-cold-placeholder" aria-hidden="true"><span></span><span></span><span></span></div>' : ''}
              </div>
            </div>
          </div>
        </section>
        <div id="monitoring-macro-grid">
          ${pending ? macroGridPlaceholder : ''}
        </div>
        <footer id="monitoring-topbar" class="monitoring-bottom-bar" aria-label="快照信息" aria-busy="${pending}">
          ${pending ? renderBottomBar(null, { pending, message }) : `<div class="monitoring-progress-banner" role="status">${statusBanner(message, "warning")}</div>`}
        </footer>
      </div>
    </div>
  `;
}

function attachMonitoringShell(root) {
  if (!root) return;
  root._monitoringSections = {
    topbar: root.querySelector("#monitoring-topbar"),
    "monitoring-macro-panel": root.querySelector("#monitoring-macro-panel"),
    "monitoring-terminal-summary": root.querySelector("#monitoring-terminal-summary"),
    "monitoring-macro-grid": root.querySelector("#monitoring-macro-grid"),
  };
}

function hasRenderedMonitoringShell() {
  const root = document.getElementById("page-root");
  return Boolean(
    root?._monitoringSections?.topbar?.isConnected &&
    root.querySelector("#monitoring-topbar"),
  );
}

function showMonitoringBanner(message, tone = "warning") {
  const root = document.getElementById("page-root");
  const target = root?.querySelector("#monitoring-topbar") || root?.firstElementChild || root;
  if (!target) return;
  target.hidden = false;
  target.querySelector?.(".monitoring-progress-banner")?.remove();
  target.insertAdjacentHTML("afterbegin", `<div class="monitoring-progress-banner">${statusBanner(message, tone)}</div>`);
}

function isMonitoringPreparing(data) {
  return Boolean(data?.refresh_enqueued && data?.refresh_task_key
    && !settledMonitoringTasks.has(data.refresh_task_key) && !getTerminalSummary(data));
}

function renderBottomBar(data, { pending = isMonitoringPreparing(data), message = "正在更新快照" } = {}) {
  // The footer reports publication time, not the age of every market input.
  // Keep this host's legacy ID so refresh/diff/error handling retains one mount.
  const raw = data?.snapshot_at ?? data?.updated_at;
  const stamp = raw ? Date.parse(raw) : NaN;
  const iso = Number.isFinite(stamp) ? new Date(stamp).toISOString() : null;
  const time = iso ? `<span>快照更新 <time datetime="${iso}">${iso.slice(0, 16).replace("T", " ")} UTC</time></span>` : "";
  const status = pending ? `<span class="monitoring-footer-status" role="status">${escapeHtml(message)}</span>` : "";
  return time + status;
}

function renderLayerChip(layer) {
  const key = layer.layer_key || layer.key;
  const label = readableText(layer.label_cn || layer.label || LAYER_LABELS[key], "宏观层");
  const rawScore = layer.score ?? layer.contribution;
  const score = rawScore === null || rawScore === undefined || rawScore === "" ? null : numeric(rawScore);
  const rawContribution = layer.contribution;
  const contribution = rawContribution === null || rawContribution === undefined || rawContribution === ""
    ? null
    : numeric(rawContribution);
  const count = layer.effective_count ?? layer.scored_count ?? 0;
  const total = layer.total_count ?? layer.indicator_count ?? 0;
  const coverage = total ? `评分 ${count}/${total}` : "无指标";
  const coverageTip =
    "该层 " + total + " 个指标中 " + count + " 个计入总分；其余为展示型指标，数据已获取但暂无评分阈值，仅展示不计分。";
  const id = metricId("monitoring", "layer", key || label);
  return `
    <article class="macro-layer-card" ${metricAttrs(id, score)}>
      <strong>${escapeHtml(label)}</strong>
      <b>${escapeHtml(score === null ? DASH : formatNumber(score, 0))}</b>
      <small title="${escapeHtml(coverageTip)}">${contribution === null ? "" : `贡献 ${escapeHtml(formatNumber(contribution, 2))} · `}${escapeHtml(coverage)}</small>
      <span class="macro-layer-bar"><i style="width:${score === null ? 0 : Math.max(0, Math.min(100, score))}%"></i></span>
    </article>
  `;
}

function renderMacroPanel(data, macro) {
  const layers = getMacroLayers(macro);
  const score = actualMacroScore(macro);
  const actualRegime = actualMacroRegime(macro);
  if (macro?.status === "unavailable" || (score === null && !actualRegime && !layers.length)) {
    return `
      <article class="monitoring-panel macro is-availability-only">
        <div class="monitoring-panel-head"><div><p class="eyebrow">MACRO</p><h2>宏观环境</h2></div></div>
        <p class="monitoring-empty-note">宏观快照暂不可用</p>
      </article>
    `;
  }
  const bias = macroBiasLabel(macro);
  const biasChip = signalMeta(bias);
  return `
    <article class="monitoring-panel macro" ${metricAttrs("monitoring:macro", score, monitoringMarketTone(actualRegime))}>
      <div class="monitoring-panel-head">
        <div>
          <p class="eyebrow">MACRO</p>
          <h2>宏观环境</h2>
        </div>
        ${chip(bias, biasChip.className)}
      </div>
      <div class="macro-score-block">
        <strong>${escapeHtml(score === null ? DASH : formatNumber(score, 0))}</strong>
        <div class="macro-score-copy">
          <strong class="macro-bias-label">${escapeHtml(bias)}</strong>
        </div>
      </div>
      <div class="macro-layer-strip">
        ${layers.map(renderLayerChip).join("") || `<p class="monitoring-empty-note">暂无分层贡献。</p>`}
      </div>
    </article>
  `;
}

function renderTechnicalCard(item) {
  const meta = signalMeta(item.signal_state || item.signal);
  const judgement = judgementMeta(item.judgement);
  const value = numeric(item.value_num ?? item.value) !== null ? formatNumber(item.value_num ?? item.value, 2) : readableText(item.value_text ?? item.value);
  const formula = item.formula || "";
  const comment = item.comment || item.rule || item.hint || "";
  return `
    <article class="technical-chip">
      <div class="technical-chip-head">
        <span>${escapeHtml(item.label || item.signal_label || item.indicator_key)}</span>
        ${chip(judgement.stateLabel, meta.className)}
      </div>
      <strong>${escapeHtml(value)}</strong>
      <small>${escapeHtml(readableText(comment, meta.hint))}</small>
      <small class="muted compact">${escapeHtml(`${judgement.axisLabel} · ${judgement.effectLabel} · ${judgement.dataLabel}`)}</small>
      ${formula ? `<small class="muted compact">${escapeHtml(formula)}</small>` : ""}
    </article>
  `;
}

function renderTerminalSummary(data) {
  const summary = getTerminalSummary(data);
  if (!summary || typeof summary !== "object") {
    if (isMonitoringPreparing(data)) {
      return `
        <article class="terminal-summary-card terminal-summary-pending" aria-busy="true">
          <div class="monitoring-panel-head">
            <div><p class="eyebrow">TERMINAL BRIEF</p><h2>全局市场摘要</h2></div>
            ${chip("摘要任务已排队", "chip-neutral")}
          </div>
          <div class="monitoring-summary-progress" role="status" aria-live="polite">
            <span class="monitoring-summary-spinner" aria-hidden="true"></span>
            <div><strong>正在更新市场摘要</strong>
</div>
          </div>
          <div class="monitoring-summary-progress-track" role="progressbar" aria-label="摘要更新任务进行中"><span></span></div>
        </article>
      `;
    }
    return `
      <article class="terminal-summary-card terminal-summary-empty">
        <div class="monitoring-panel-head">
          <div>
            <p class="eyebrow">TERMINAL BRIEF</p>
            <h2>全局市场摘要</h2>
          </div>
          ${chip("等待数据", "chip-neutral")}
        </div>
        <p>摘要暂不可用，宏观、技术与结构数据待更新。</p>
      </article>
    `;
  }
  const modules = summary.module_scores || {};
  const moduleLabels = {
    macro: "宏观",
    technical_trend: "趋势",
    momentum_volume: "动量成交",
    volatility: "波动",
    structure: "结构",
    event_risk: "事件",
  };
  // Short label of which indicators feed each technical sub-module. The
  // standalone '技术观测' panel was removed; instead the terminal summary
  // shows a one-line evidence annotation per technical module so users can
  // still tell what evidence is behind '趋势 / 动量 / 波动'. Non-technical
  // modules (macro / structure / event_risk) intentionally have no evidence
  // line because their inputs aren't on this chart.
  const moduleEvidence = {
    technical_trend: "EMA 20/50/200、MACD 柱、BOLL 宽度、VWAP 斜率",
    momentum_volume: "RSI 14、KDJ、CCI、OBV、VWAP 价差",
    volatility: "ATR 14、NATR 14、ADX 14、+DI/-DI、Percent B",
  };
  const moduleVotes = ["macro", "technical_trend", "momentum_volume", "volatility", "structure", "event_risk"]
    .map((key) => {
      const item = modules[key] || {};
      const meta = signalMeta(item.impact || item.state);
      const score = item.score !== null && item.score !== undefined && numeric(item.score) !== null ? formatNumber(item.score, 0) : DASH;
      const publishedStructure = key === "structure"
        && item.evidence?.some((entry) => entry.raw_values?.publication?.snapshot_version);
      const evidence = publishedStructure ? item.reason : moduleEvidence[key];
      // UI3-HIER-001: 占位态（数据不足/待确认）降权，让有结论的模块格在
      // 3 秒扫视内可辨。占位判定与后端语义一致：impact=unknown 或状态文本
      // 是显式占位词，都不是分析结论。基础类名与修饰符用空格拼接，保证
      // css_audit 的 class 扫描器能识别字面量。
      const rawState = readableText(item.state, "待确认");
      const stateText = ["unknown", "missing", "pending", "unavailable"].includes(String(rawState).toLowerCase())
        ? (key === "structure" ? "结构方向待确认" : "待确认") : rawState;
      const isPlaceholder = item.impact === "unknown"
        || ["数据不足", "待确认", "状态待确认"].includes(stateText);
      const placeholderClass = isPlaceholder ? "is-placeholder" : "";
      const id = metricId("monitoring", "terminal", key);
      return `
        <article class="terminal-summary-vote ${placeholderClass}" data-vote-tone="${escapeHtml(meta.className || "")}" ${metricAttrs(id, score)}>
          <div class="terminal-summary-vote-head">
            <span>${escapeHtml(moduleLabels[key] || key)}</span>
            <small class="terminal-summary-vote-score">${escapeHtml(score)}</small>
          </div>
          <strong>${escapeHtml(stateText)}</strong>
          ${item.impact === "unknown" ? "" : chip(impactLabel(item.impact || item.state), meta.className)}
          ${evidence ? `<small class="terminal-summary-evidence">证据：${escapeHtml(evidence)}</small>` : ""}
        </article>
      `;
    })
    .join("");
  const regime = summary.range_state && summary.range_state !== "NONE"
    ? rangeStateLabel(summary)
    : readableText(summary.regime, "状态待确认");
  // The shared range contract already carries the sub-direction. Keep one
  // market-state chip and avoid rendering a second, potentially conflicting bias.
  const bias = readableText(summary.bias, "中性");
  const regimeTone = summary.range_state && summary.range_state !== "NONE"
    ? rangeStateTone(summary)
    : ["上行震荡", "强趋势偏多", "温和偏多", "多头修复"].includes(regime)
    ? "bullish"
    : ["下行震荡", "空头加速", "弱势下行", "高波动风险"].includes(regime)
    ? "bearish"
    : "neutral";
  const regimeMeta = signalMeta(regimeTone);
  // Older LKG snapshots can retain the superseded execution caveat even after
  // the summary engine copy is updated. Remove it at presentation time so a
  // stale-but-valid snapshot does not bring the redundant sentence back.
  const headline = readableText(summary.headline, "全局摘要正在等待关键输入。")
    .replace("追空质量取决于反弹失败或前低跌破确认。", "")
    .trim();
  // UI3-JOUR-001: 结论的周期归属 + 等待态引导。结构化字段来自
  // cross_page_consistency.apply_check_to_monitoring_summary；旧快照缺字段时
  // 回退识别 regime/headline，保证 LKG 展示也不再是死胡同。
  const timeframeKey = String(summary.canonical_timeframe || "");
  const timeframeLabel = readableText(summary.canonical_timeframe_label, "")
    || ({ "1d": "日线", "4h": "4H", "1w": "周线" })[timeframeKey]
    || "";
  const timeframeBadge = timeframeLabel
    ? `<span class="terminal-summary-timeframe" title="全局方向结论所依据的周期投影">${chip(`${timeframeLabel}投影`, "chip-info")}</span>`
    : "";
  const pendingStrategy = summary.pending_strategy === true
    || regime === "等待方向确认"
    || headline.includes("尚未齐备");
  const guidance = pendingStrategy
    ? '<p class="terminal-summary-guidance">下一步：<a data-page-link="ai-strategy" href="/strategy-page">查看策略页扫描状态</a>。</p>'
    : "";
  // UI3 摘要层级：依据 / 阻断原因单独成行（strategy_implication），
  // 不再与结论硬接在同一句里；旧 LKG 快照没有该字段时保持原样。
  const implication = readableText(summary.strategy_implication, "");
  const implicationLine = implication
    ? `<p class="terminal-summary-implication">${escapeHtml(implication)}</p>`
    : "";
  // 2026-10-11（跨页闭环）：cross_page_check 由后端 compare_published_conclusions
  // 下发——canonical 方向永远以统一策略为准（rival verdict 不进 headline），
  // 但监控技术面与策略方向冲突 / 周期分歧时必须把核验结论显性给用户，
  // 不能静默吞掉。aligned / pending 状态不渲染注记（无新信息）。
  const crossCheck = summary.cross_page_check && typeof summary.cross_page_check === "object"
    ? summary.cross_page_check
    : null;
  const crossCheckStatus = String(crossCheck?.status || "");
  const crossCheckLine = ["conflict", "timeframe_divergence"].includes(crossCheckStatus) && crossCheck?.message
    ? `<p class="terminal-summary-cross-check" data-check-status="${escapeHtml(crossCheckStatus)}" role="status">${escapeHtml(crossCheck.message)}</p>`
    : "";
  return `
    <article class="terminal-summary-card">
      <div class="terminal-summary-head">
        <div>
          <p class="eyebrow">TERMINAL BRIEF</p>
          <h2>全局市场摘要</h2>
        </div>
        <div class="terminal-summary-badges">
          ${timeframeBadge}
          ${chip(regime, regimeMeta.className)}
        </div>
      </div>
      <p class="terminal-summary-headline">${escapeHtml(headline)}</p>
      ${implicationLine}
      ${crossCheckLine}
      ${guidance}
      <div class="terminal-summary-votes">${moduleVotes}</div>
    </article>
  `;
}

function renderMacroIndicatorCard(item) {
  const bias = macroBiasMeta(item.direction_label || item.direction || item.signal_state || item.impact);
  const source = readableText(item.source_provider || item.source || item.provider, "宏观");
  const time = item.observation_ts || item.updated_at || item.timestamp;
  const layer = readableText(item.layer_label || item.layer || item.category, "宏观");
  const id = metricId("monitoring", "indicator", item.indicator_key || item.key || item.label);
  return `
    <article class="macro-indicator-card" ${metricAttrs(id, macroDisplayValue(item), bias.className)}>
      <div class="macro-indicator-head">
        <strong>${escapeHtml(macroTitle(item))}</strong>
        ${chip(bias.label, bias.className)}
      </div>
      <b>${escapeHtml(macroDisplayValue(item))}</b>
      <div class="macro-indicator-foot">
        <span>${escapeHtml(layer)} · ${escapeHtml(source)}</span>
        <time>${escapeHtml(time ? formatDateOnly(time) : DASH)}</time>
      </div>
    </article>
  `;
}

function isHiddenMacroDisplayItem(item) {
  return [item?.layer, item?.layer_label, item?.category]
    .map(normalizeKey)
    .some((value) => HIDDEN_MACRO_DISPLAY_LAYERS.has(value));
}

function renderMacroIndicatorGrid(macro) {
  const all = getMacroIndicators(macro);
  const displayed = all.filter((item) => !isHiddenMacroDisplayItem(item));
  const visible = displayed.filter(validMacroIndicator);

  // 按类别分组
  const groups = new Map();
  for (const item of visible) {
    const layer = readableText(item.layer_label || item.layer || item.category, "综合");
    if (!groups.has(layer)) groups.set(layer, []);
    groups.get(layer).push(item);
  }

  // 按 LAYER_LABELS 定义的顺序排列组
  const layerOrder = ["rates_policy", "inflation", "growth", "liquidity", "cross_asset"];
  const orderedGroups = [];
  for (const key of layerOrder) {
    const label = LAYER_LABELS[key] || key;
    if (groups.has(label)) orderedGroups.push([label, groups.get(label)]);
  }
  // 补充未在 LAYER_LABELS 中定义的组
  for (const [label, items] of groups.entries()) {
    if (!orderedGroups.find(([l]) => l === label)) orderedGroups.push([label, items]);
  }

  // 默认折叠：新发现的组自动折叠，已保留状态的沿用旧值。
  // 解耦批视觉修缮（2026-10-11）：首个组默认展开——全部折叠时明细区
  // 近一整屏只有重复的"展开"按钮，首屏扫不到任何指标内容（§7.10 密度）。
  // 用户显式展开/收起过的组沿用其偏好，不受默认值影响。
  orderedGroups.forEach(([label], groupIndex) => {
    if (!macroGroupCollapsed.has(label)) {
      macroGroupCollapsed.set(label, groupIndex > 0);
    }
  });
  // 记录当前顺序用于 diff 更新定位
  macroGroupOrder = orderedGroups.map(([label]) => label);

  const gridContent = orderedGroups.length
    ? orderedGroups.map(([label, items]) => {
      const isCollapsed = macroGroupCollapsed.get(label);
      const eyebrowKey = layerOrder.find((k) => LAYER_LABELS[k] === label) || "macro";
      return `
      <article class="card macro-indicator-group${isCollapsed ? " is-collapsed" : ""}" data-macro-group="${escapeHtml(label)}">
        <div class="section-head">
          <div>
            <p class="eyebrow">${escapeHtml(EYEBROW_LABELS[eyebrowKey] || "MACRO LAYER")}</p>
            <h3>${escapeHtml(label)}</h3>
            <span class="macro-group-count">${escapeHtml(`${items.length} 项指标`)}</span>
          </div>
          ${renderDisclosureToggle({
            controls: `macro-group-body-${label}`,
            expanded: !isCollapsed,
            expandLabel: "展开",
            collapseLabel: "收起",
            className: "macro-group-toggle",
            data: { toggleGroup: label },
          })}
        </div>
        <div id="macro-group-body-${escapeHtml(label)}" class="macro-group-cards" ${isCollapsed ? "hidden" : ""}>
          ${items.map(renderMacroIndicatorCard).join("")}
        </div>
      </article>`;
    }).join("")
    : `<p class="monitoring-empty-note">暂无可展示宏观指标。</p>`;

  return `
    <section class="monitoring-surface monitoring-detail-panel">
      <div class="section-heading-row">
        <div>
          <p class="eyebrow">MACRO DETAIL</p>
          <h2>宏观指标明细</h2>
        </div>
        <button id="monitoring-refresh" class="primary-button monitoring-refresh button compact" type="button">刷新监控</button>
      </div>
      <div class="macro-indicator-grid">
        ${gridContent}
      </div>
    </section>
  `;
}

function renderDashboard(data) {
  const macro = getMacroPayload(data);
  const footer = renderBottomBar(data);
  return `
    <section class="monitoring-surface monitoring-summary-surface">
      <div class="monitoring-snapshot-grid monitoring-snapshot-grid-full">
        ${renderMacroPanel(data, macro)}
        ${renderTerminalSummary(data)}
      </div>
    </section>
    ${renderMacroIndicatorGrid(macro)}
    <footer id="monitoring-topbar" class="monitoring-bottom-bar" aria-label="快照信息" aria-busy="${isMonitoringPreparing(data)}" ${footer ? "" : "hidden"}>${footer}</footer>
  `;
}

// V1.5.4 C11: diff update. On the first render, build a stable shell
// with named containers; on subsequent renders, only swap the
// innerHTML of each container. The shell survives across refreshes,
// so the browser does not re-parse the layout box for the page
// itself, and the only work per refresh is re-rendering the 5 leaf
// HTML strings. The previous full-DOM rebuild paid ~30-60 ms per
// refresh on a mid-range laptop because the page shell (~3 KB of
// divs) was re-parsed on every refresh.
const MONITORING_SECTION_IDS = [
  "monitoring-topbar",
  "monitoring-macro-panel",
  "monitoring-terminal-summary",
  "monitoring-macro-grid",
];

function applyMonitoringDiff(data, options = {}) {
  data = retainMonitoringBundle(data);
  const root = document.getElementById("page-root");
  if (!root) {
    setRoot(renderDashboard(data));
    return data;
  }
  if (!hasRenderedMonitoringShell()) {
    root.innerHTML = renderShellFallback("正在读取最近快照", true);
    attachMonitoringShell(root);
  }
  const macro = getMacroPayload(data);
  const sections = root._monitoringSections;
  metricRegistry.clear();
  sections.topbar.innerHTML = renderBottomBar(data);
  sections.topbar.hidden = !sections.topbar.innerHTML.trim();
  sections.topbar.setAttribute("aria-busy", String(isMonitoringPreparing(data)));
  sections["monitoring-macro-panel"].innerHTML = renderMacroPanel(data, macro);
  sections["monitoring-terminal-summary"].innerHTML = renderTerminalSummary(data);
  sections["monitoring-macro-grid"].innerHTML = renderMacroIndicatorGrid(macro);
  metricRegistry.forEach((next, id) => {
    const previous = previousMetricValues.get(id);
    const element = root.querySelector(`[data-monitoring-metric="${CSS.escape(id)}"]`);
    if (previous && element) {
      animateValueChange(element, previous.value, next.value, { signal: pageController?.signal });
      animateStateChange(element, previous.state, next.state, { signal: pageController?.signal });
    }
  });
  previousMetricValues = new Map(metricRegistry);
  bindMacroGroupToggles();
  updatePageContext({});
  researchDivergence?.render();
  revealContentOnce(root, { signal: pageController?.signal,
    selector: "#monitoring-topbar, #monitoring-macro-panel, #monitoring-terminal-summary, #monitoring-macro-grid" });
  if (options.skeleton) {
    // noop: skeleton handled by the caller
  }
  if (data.__retainedMonitoring) showMonitoringBanner(RETAINED_SNAPSHOT_MESSAGE, "warning");
  return data;
}

function queueWarmup() {
  const { instrumentId, timeframe } = currentSelection();
  const key = `${instrumentId}:${timeframe}`;
  if (queuedKeys.has(key)) return;
  queuedKeys.add(key);
  scheduleIdlePrecompute({
    page: "monitoring-overview",
    current_page: "monitoring-overview",
    instrumentId,
    instrument_id: instrumentId,
    timeframe,
    reason: "monitoring_page_visible",
    priority: 5,
  });
}

async function applyCompletedMonitoringTask(bundle, controller, instrumentId, timeframe, depth = 0) {
  const taskKey = bundle?.refresh_task_key;
  if (!bundle?.refresh_enqueued || !taskKey || depth > 1) return;
  try {
    await waitForPrecomputeTask(taskKey, { signal: controller.signal });
    if (controller.signal.aborted || activeController !== controller) return;
    settledMonitoringTasks.add(taskKey);
    await waitForAbortableDelay(250, controller.signal);
    let refreshed = await api.getMonitoringDashboard(instrumentId, timeframe, {
      force: true,
      signal: controller.signal,
      timeoutMs: 30000,
    });
    if (controller.signal.aborted || activeController !== controller) return;
    refreshed = applyMonitoringDiff(refreshed);
    lastRenderedBundle = refreshed;
    rememberMonitoringBundle(refreshed, instrumentId, timeframe);
    bindRefreshButton();
    if (refreshed?.refresh_task_key && refreshed.refresh_task_key !== taskKey) {
      await applyCompletedMonitoringTask(refreshed, controller, instrumentId, timeframe, depth + 1);
    }
  } catch (error) {
    if (error?.name === "AbortError") return;
    console.warn("monitoring background refresh failed", error);
    if (activeController === controller) {
      settledMonitoringTasks.add(taskKey);
      if (lastRenderedBundle) applyMonitoringDiff(lastRenderedBundle);
      showMonitoringBanner("后台更新未完成，已保留上一份可用快照。", "warning");
    }
  }
}

function bindRefreshButton() {
  const button = document.querySelector(".monitoring-refresh");
  if (!button || boundRefreshButtons.has(button)) return;
  boundRefreshButtons.add(button);
  button.addEventListener("click", refreshMonitoring, { signal: pageController?.signal });
}

async function refreshMonitoring() {
    const owner = pageController;
    if (!owner || owner.signal.aborted) return;
    const button = document.querySelector(".monitoring-refresh");
    if (refreshInFlight) return;
    // A late response from the previous background load must not replace the
    // snapshot produced by this explicit refresh.
    activeController?.abort();
    const controller = new AbortController();
    activeController = controller;
    void researchDivergence?.update({ force: true });
    refreshInFlight = true;
    button.disabled = true;
    button.textContent = "刷新中";
    const { instrumentId, timeframe } = currentSelection();
    let refreshFailed = false;
    const noteRefreshFailure = (error) => {
      if (error?.name === "AbortError") throw error;
      console.warn("monitoring data refresh failed", error);
      refreshFailed = true;
      return null;
    };
    try {
      await api.refreshMacro({ signal: controller.signal }).catch(noteRefreshFailure);
      if (controller.signal.aborted || pageController !== owner || activeController !== controller) return;
      await api.refreshMonitoringDashboard(instrumentId, timeframe, { timeoutMs: 30000, signal: controller.signal }).catch(noteRefreshFailure);
      if (controller.signal.aborted || pageController !== owner || activeController !== controller) return;
      const [bundle, macro] = await Promise.all([
        api.getMonitoringDashboard(instrumentId, timeframe, {
          force: true,
          timeoutMs: 30000,
          signal: controller.signal,
        }),
        api.getMacroOverview({
          force: true,
          timeoutMs: 30000,
          signal: controller.signal,
        }).catch(noteRefreshFailure),
      ]);
      if (controller.signal.aborted || pageController !== owner || activeController !== controller) return;
      let enhancedBundle = mergeMacroIntoBundle(bundle, macro);
      settledMonitoringTasks.delete(enhancedBundle.refresh_task_key);
      enhancedBundle = applyMonitoringDiff(enhancedBundle);
      if (refreshFailed) {
        document.querySelector(".monitoring-surface")?.insertAdjacentHTML(
          "afterbegin",
          statusBanner("部分数据刷新未完成，当前显示可用快照。", "warning"),
        );
      }
      lastRenderedBundle = enhancedBundle;
      rememberMonitoringBundle(enhancedBundle, instrumentId, timeframe);
      void applyCompletedMonitoringTask(enhancedBundle, controller, instrumentId, timeframe);
      bindRefreshButton();
      queueWarmup();
    } catch (error) {
      if (controller.signal.aborted || pageController !== owner || activeController !== controller) return;
      console.warn("monitoring refresh failed", error);
      const page = document.querySelector(".monitoring-surface");
      if (page) {
        page.insertAdjacentHTML(
          "afterbegin",
          statusBanner("刷新失败，已保留上一份可用快照。", "warning"),
        );
      }
    } finally {
      if (pageController === owner) refreshInFlight = false;
      if (button.isConnected) {
        button.disabled = false;
        button.textContent = "刷新监控";
      }
    }
}

// 2026-08-15: helper that clears the dim class on the five stable section
async function loadDashboard() {
  if (activeController) activeController.abort();
  settledMonitoringTasks.clear();
  const controller = new AbortController();
  activeController = controller;
  const { instrumentId, timeframe } = currentSelection();
  const storedBundle = readStoredMonitoringBundle(instrumentId, timeframe);
  if (!hasRenderedMonitoringShell()) {
    if (storedBundle) {
      try {
        applyMonitoringDiff(storedBundle);
        lastRenderedBundle = storedBundle;
        bindRefreshButton();
        showMonitoringBanner("正在读取最近快照", "loading");
      } catch (error) {
        console.warn("monitoring stored snapshot render failed", error);
        setRoot(renderShellFallback("正在读取最近快照", true));
        attachMonitoringShell(document.getElementById("page-root"));
      }
    } else {
      setRoot(renderShellFallback("正在读取最近快照", true));
      attachMonitoringShell(document.getElementById("page-root"));
    }
  } else {
    showMonitoringBanner("正在读取最近快照", "loading");
  }

  let bundle = null;
  void researchDivergence?.update();
  const macroPromise = api.getMacroOverview({
    signal: controller.signal,
    timeoutMs: 30000,
  }).catch((error) => {
    if (error?.name !== "AbortError") {
      console.warn("monitoring macro enhancement failed", error);
    }
    return null;
  });
  try {
    bundle = await api.getMonitoringDashboard(instrumentId, timeframe, {
      signal: controller.signal,
      timeoutMs: 30000,
    });
  } catch (error) {
    if (error?.name === "AbortError") {
      return;
    }
    console.warn("monitoring snapshot fetch failed", error);
    // LKG = a real rendered bundle, not just a warming shell on screen.
    // Cold-start failures must not claim a previous snapshot exists.
    if (lastRenderedBundle && hasRenderedMonitoringShell()) {
      settledMonitoringTasks.add(lastRenderedBundle.refresh_task_key);
      applyMonitoringDiff(lastRenderedBundle);
      showMonitoringBanner("监控快照读取失败，已保留上一份可用快照。", "warning");
    } else {
      setRoot(renderShellFallback("监控快照暂不可用；可刷新或稍后自动更新。"));
      attachMonitoringShell(document.getElementById("page-root"));
    }
    return;
  }

  try {
    if (controller.signal.aborted || activeController !== controller) return;
    bundle = applyMonitoringDiff(bundle);
    lastRenderedBundle = bundle;
    rememberMonitoringBundle(bundle, instrumentId, timeframe);
    bindRefreshButton();
    queueWarmup();
    void applyCompletedMonitoringTask(bundle, controller, instrumentId, timeframe);
    macroPromise.then((macro) => {
      if (!macro || !lastRenderedBundle || controller.signal.aborted || activeController !== controller) return;
      try {
        let enhancedBundle = mergeMacroIntoBundle(lastRenderedBundle, macro);
        enhancedBundle = applyMonitoringDiff(enhancedBundle);
        lastRenderedBundle = enhancedBundle;
        rememberMonitoringBundle(enhancedBundle, instrumentId, timeframe);
        bindRefreshButton();
      } catch (error) {
        console.error("monitoring macro enhancement render failed", error);
      }
    });
  } catch (error) {
    console.error("monitoring render failed", {
      error,
      bundleStatus: bundle?.status,
      bundleKeys: bundle && Object.keys(bundle),
    });
    if (lastRenderedBundle && hasRenderedMonitoringShell()) {
      showMonitoringBanner("页面更新异常，已保留上一份可用快照。", "warning");
    } else {
      setRoot(renderShellFallback("页面渲染异常；可刷新或稍后自动更新。"));
      attachMonitoringShell(document.getElementById("page-root"));
    }
  }
}

export async function renderMonitoring({ commands } = {}) {
  // Old dashboard bookmarks must not restore a removed detail panel.
  const url = new URL(window.location.href);
  if (url.searchParams.has("inspect")) {
    url.searchParams.delete("inspect");
    window.history.replaceState(window.history.state, "", url);
  }
  pageController?.abort();
  pageController = new AbortController();
  researchDivergence = mountResearchDivergence({
    root: document.getElementById("page-root"), anchor: "#monitoring-terminal-summary", signal: pageController.signal,
    selection: currentSelection,
  });
  refreshInFlight = false;
  commands?.register({ id: "monitoring:refresh", label: "刷新当前监控", enabled: () => !refreshInFlight, run: refreshMonitoring });
  const loadPromise = loadDashboard().catch((error) => {
    console.error("monitoring:load:error", error);
  });
  bindMacroGroupToggles();
  const guideFab = mountPageGuide("monitoring-overview");
  return {
    async unmount() {
      pageController?.abort();
      pageController = null;
      researchDivergence = null;
      guideFab.unmount();
      activeController?.abort();
      activeController = null;
      settledMonitoringTasks.clear();
      previousMetricValues.clear();
      metricRegistry.clear();
      void loadPromise.catch(() => null);
    },
    async pause() {},
    async resume() {},
  };
}

// 宏观指标分组折叠 — 直接绑定到每个按钮（在渲染后调用）
function bindMacroGroupToggles() {
  document.querySelectorAll(".macro-group-toggle").forEach((btn) => {
    // 避免重复绑定：如果已有 data-bound 标记则跳过
    if (btn.dataset.bound === "1") return;
    btn.dataset.bound = "1";
    btn.addEventListener("click", () => {
      const label = btn.dataset.toggleGroup;
      const group = btn.closest(".macro-indicator-group");
      if (!group || !label) return;
      const body = group.querySelector(".macro-group-cards");
      if (!body) return;
      const wasCollapsed = macroGroupCollapsed.get(label);
      macroGroupCollapsed.set(label, !wasCollapsed);
      group.classList.toggle("is-collapsed", !wasCollapsed);
      body.hidden = !wasCollapsed;
      setDisclosureState(btn, wasCollapsed);
    });
  });
}
