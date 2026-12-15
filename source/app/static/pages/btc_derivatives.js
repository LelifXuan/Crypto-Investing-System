import { renderContractTables } from "../ui/futuresTable.js";
import { renderFuturesEvidence, mountFuturesEvidence, futuresVenueLabel } from "../ui/futuresEvidence.js";
import { api } from "../core/api.js";
import { HISTORY_WINDOWS, chartViewKey, historyCoverage, historyRangeLabel, historyWindowState, projectBtcChart } from "./btcChartScope.js?v=btc-leverage-20261119";
import { hasHistoryContract, historyAsOf, historyChartOptions, leverageAvailability } from "./btcHistory.js?v=btc-leverage-20261119";
import {
  escapeHtml,
  formatDateTime,
  formatNumber,
  hydrateKnowledgeTooltips,
  knowledgeTooltip,
  revealStagger,
  setRoot,
  statusBanner,
} from "../core/dom.js";
import {
  barDataset,
  destroyChart,
  destroyChartsForPage,
  formatChartValue,
  getSeriesColor,
  lineDataset,
  observeChartsForPage,
  renderChart,
  scheduleChartBuild,
} from "../ui/charts.js";
import { renderGovernanceLedger } from "../ui/governanceLedger.js";
import { rangeStateLabel } from "../core/rangeState.js";
import { formatSnapshotTime, snapshotFreshnessDetail } from "../core/freshness.js";
import { mountPageGuide } from "../ui/pageGuideFab.js";
import { mountDropdown } from "../ui/dropdown.js";
import { renderDisclosureToggle, setDisclosureState } from "../ui/disclosure.js";
// 2026-08-27 §13.2 #4 cleanup: chart series colors now resolve through
//   getSeriesColor(label) → ui/charts.js → --series-* tokens in
//   editorial.css. The previous 43-entry CHART_COLORS map lived only in
//   this file and was mirrored (often with drift) in analysis.js and
//   gold_v5.js. See docs/design-guidelines.md §7.9 for the chart palette
//   contract. Six-label rotation covers the rare case where a dataset's
//   label isn't registered in CHART_SERIES (e.g. legacy alias not yet
//   routed) so the fallback still reads as a series token, not a literal
//   hex.
const FALLBACK_PALETTE_LABELS = [
  "MACD", "Put Wall", "EMA50", "IV", "Basis", "Max Pain",
];
const FALLBACK_CHART_IDS = [
  "leverage_pressure_timeline",
  "strike_surface",
  "key_levels_history",
  "options_risk_premium_history",
];

// Stable mapping from each decision card id to a knowledge-base term id.
// Each card surfaces a user-facing concept (regime / risk / protection cost);
// the tooltip link uses these term ids so users can click through to the
// knowledge entry. The contract is locked by
// tests/test_btc_derivatives_decision_tooltips.py.
const DECISION_CARD_TERM = {
  market_state: "regime",
  primary_risk: "wall-strength",
  strategy_implication: "protection-cost",
};

let requestController = null;
let pageEpoch = 0;
let pageMounted = false;
let dashboard = null;
let autoRefreshAttempted = false;
let snapshotRecoveryRequired = false;
let snapshotRecoveryAttempts = 0;
let loadingRequest = null;
let dashboardScopeKey = "";
let initialDashboardRevealPlayed = false;
let pageGuideFab = null;
let isAuditGroupCollapsed = true;
let futuresDetailsOpen = false;
let interactionController = null;
let chartResizeObserver = null;
let dropdownInstances = [];
let renderRevision = 0;
const canvasSignatures = new WeakMap();
const chartWindows = { ...HISTORY_WINDOWS };

const RISK_CHART_VIEWS = Object.freeze({
  sentiment: {
    title: "期权情绪",
    insight: "方向需求",
    labels: new Set(["25D Skew", "Put/Call OI", "Put/Call Volume"]),
    axes: new Set(["y_ratio", "y_skew"]),
  },
  hedge_cost: {
    title: "保护成本",
    insight: "对冲定价",
    labels: new Set(["Call 保护成本", "Put 保护成本", "借记价差成本"]),
    axes: new Set(["y_cost"]),
  },
});

// UI3-DEN-002: 期权情绪/保护成本过去只有单快照 2–3 个数据点，却占 ~400px 的
// 时序图尺寸（大图小信息）。数据点不足以构成时序图时降格为紧凑指标表；
// 后端积累历史（> 3 个点）后同一张卡自动升格回时序图，无需前端再改。
const RISK_SNAPSHOT_POINT_LIMIT = 3;
const SHORT_HISTORY_POINT_LIMIT = 12;
// 2026-07-25: the wall-migration chart (and the rest of the
// dashboard) age every minute, but the page had no auto-refresh —
// users would leave the tab open across a session and see stale
// labels frozen at first load. Drive a cheap cache-first reload
// every AUTO_REFRESH_MS so the chart catches up without manual
// clicks. Manual "刷新" still uses refresh=true (job+force); this
// loop is read-only and aborts cleanly on unmount/pause.
const AUTO_REFRESH_MS = 60000;
let autoRefreshTimer = null;
let filters = {
  window: "",
  expiryMode: "fixed",
  maturityBucket: "60D",
  selectedExpiry: "",
  strikeRangePct: "30",
};

const WINDOW_LABELS = {
  "all": "全部记录",
  "": "各图默认窗口",
  "30D": "短期 30D",
  "90D": "中期 90D",
  "180D": "长期 180D",
  "365D": "全年 365D",
};

function number(value, digits = 2) {
  return value === null || value === undefined || value === ""
    ? "—"
    : formatNumber(Number(value), digits);
}

function percent(value, digits = 2) {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = Number(value);
  // Funding can be much smaller than 0.01%; the shared price formatter caps
  // precision at two decimals, so it must not format these percentage rates.
  return Number.isFinite(numeric)
    ? `${(numeric * 100).toLocaleString("en-US", { maximumFractionDigits: Math.max(0, Math.min(digits, 8)) })}%`
    : "—";
}

function finiteOptionalNumber(value) {
  if (value === null || value === undefined || typeof value === "boolean"
    || (typeof value === "string" && value.trim() === "")) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function displayState(value) {
  return {
    live: "实时",
    stale: "最近真实缓存",
    data_insufficient: "数据不足",
    fixture: "示例数据",
    healthy: "正常",
    degraded: "受限",
    failed: "不可用",
    circuit_open: "熔断中",
    unknown: "状态未知",
    ok: "可用",
    partial: "部分可用",
  }[value] || "状态未知";
}

function money(value) {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = Number(value);
  return Number.isFinite(numeric) ? `$${formatNumber(numeric, 0)}` : "—";
}

function optionMoney(value) {
  const currency = dashboard?.options?.price_currency;
  if (currency === undefined || currency === "USD") return money(value);
  if (value === null || value === undefined || value === "") return "—";
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return "—";
  return `${formatNumber(numeric, 0)}${currency ? ` ${escapeHtml(currency)}` : ""}`;
}

function currentSnapshot(value) {
  return value?.snapshot_state === "live" && !value.is_stale &&
    !["stale", "expired", "stale_revalidating"].includes(value.cache_state);
}

function hasUsableDashboard(value) {
  if (!currentSnapshot(value)) return false;
  const readable = value.futures?.rows?.some((row) => ["mark_price", "open_interest_usd", "open_interest_quote", "native_open_interest", "funding_rate"].some((field) => {
    const raw = row[field];
    if (raw === null || raw === undefined || typeof raw === "boolean" || String(raw).trim() === "") return false;
    const number = Number(raw);
    return Number.isFinite(number) && (field === "funding_rate" || (field === "mark_price" ? number > 0 : number >= 0));
  }));
  return readable || Boolean(priceOiReadings(value)) || Object.values({...value.futures?.charts, ...value.options?.charts})
    .some((chart) => chart?.status === "ok");
}

function dashboardQuery() {
  // Read a bounded published history once; windows and strike zoom are local
  // display projections, not new snapshot identities or source refresh jobs.
  return { ...filters, window: "365D", strikeRangePct: "all" };
}

function allCharts() {
  // The futures comparison owns its DOM/SVG; only historical/options canvases use this queue.
  const knownCharts = new Set(FALLBACK_CHART_IDS);
  const merged = {
    ...(dashboard?.futures?.charts || {}),
    ...(dashboard?.options?.charts || {}),
  };
  return Object.fromEntries(
    Object.entries(merged).filter(([chartId]) => knownCharts.has(chartId))
  );
}

function syncFiltersFromDashboard() {
  const selection = dashboard?.selection || {};
  const expiries = dashboard?.options?.standard_expiries || dashboard?.options?.expiries || [];
  // The page exposes one supported mode, so it is a locked context value
  // rather than a one-item dropdown. Keep the request state aligned with the
  // visible control and derive the selected expiry from the effective snapshot.
  const expiryMode = "fixed";
  filters = {
    window: "365D",
    expiryMode,
    maturityBucket: selection.maturity_bucket || "60D",
    selectedExpiry: selection.selected_expiry
      || selection.effective_expiry
      || dashboard?.maturity_selection?.expiry
      || expiries[0]
      || "",
    strikeRangePct: filters.strikeRangePct,
  };
}

function confidenceLabel(value) {
  return { high: "高置信度", medium: "中等置信度", low: "低置信度" }[value] || "低置信度";
}

function confidenceChip(value) {
  const label = confidenceLabel(value);
  const tone = value === "high" ? "bullish" : value === "low" ? "bearish" : "neutral";
  return `<span class="btc-confidence-chip" data-tone="${tone}">${escapeHtml(label)}</span>`;
}

function protectionCostText() {
  const regime = dashboard?.options?.metrics?.protection_cost_regime || {};
  const value = regime.current_put_cost_pct;
  if (value === null || value === undefined || value === "" || !Number.isFinite(Number(value)) || Number(value) < 0) {
    return "保护报价待更新";
  }
  // During a filter refresh, `filters` can already name the next bucket while
  // the visible dashboard still contains the previous snapshot.
  const bucket = dashboard?.selection?.maturity_bucket || "当前期限";
  return `${bucket} Put 保护报价估算 ${percent(value)}；历史比较口径尚未校准，暂不评价贵便宜`;
}

function heroMarketVerdict() {
  if (!dashboard) {
    // UI3-PERF-001: warming copy must state what is being prepared and that
    // the wait is bounded — silence reads as "the page is broken".
    return "正在读取期货、期权与保护成本数据。";
  }
  const blocks = dashboard?.joint_analysis?.inference_blocks || [];
  const block = (id) => blocks.find((item) => item.id === id) || {};
  const futures = block("futures");
  const options = block("options");
  const state = dashboard?.snapshot_state || dashboard?.data_quality?.mode;
  if (state === "data_insufficient") {
    return "衍生品数据不足，等待更新。";
  }
  const main = futures.conclusion || options.conclusion || "多空暂不明朗";
  const second = `，${protectionCostText()}`;
  return `${main}${second}。`;
}

function renderHero({ banner = "", freshness = "" } = {}) {
  return `
    <section class="hero-card btc-derivatives-hero">
      <div>
        <p class="eyebrow">BTC DERIVATIVES COCKPIT</p>
        <h2 class="page-display-title">杠杆、波动率与保护成本</h2>
        <p>${escapeHtml(heroMarketVerdict())}</p>
      </div>
      <div class="btc-hero-actions">
        <span>${escapeHtml(displayState(dashboard?.snapshot_state || dashboard?.data_quality?.mode))}</span>
        <div class="btc-refresh-stack">

          ${freshness ? `<small class="btc-refresh-freshness">${escapeHtml(freshness)}</small>` : ""}
        </div>
      </div>
    </section>
    ${banner}
  `;
}

function priceOiReadings(value = dashboard) {
  const pair = value?.futures?.price_oi;
  if (!pair || pair.formula_version !== "perp-price-oi-24h.v1" || pair.instrument !== "BTCUSDT"
    || pair.product !== "USDT_PERPETUAL" || pair.oi_unit !== "BTC" || pair.price_currency !== "USDT"
    || pair.decision_use !== "descriptive_named_contract_only"
    || !["bybit", "binance_futures"].includes(pair.provider) || pair.availability !== "ready"
    || Date.parse(pair.end_at) - Date.parse(pair.start_at) !== 24 * 3600000
    || !(Date.parse(pair.end_at) <= Date.parse(value.data_timestamp))
    || [pair.price_change_pct, pair.oi_change_pct].some((v) => v === null || v === undefined || v === "" || typeof v === "boolean" || !Number.isFinite(Number(v)))) return "";
  const clock = (v) => new Date(v).toISOString().slice(0,16).replace("T", " ");
  const signed = (v) => `${Number(v) > 0 ? "+" : ""}${percent(v)}`;
  return `<div class="btc-price-oi-readings" data-price-oi-provider="${pair.provider}">
    <small>${escapeHtml(futuresVenueLabel(pair.provider))} · BTCUSDT 永续 · 24h</small>
    <dl><div><dt>标记价</dt><dd>${signed(pair.price_change_pct)}</dd></div><div><dt>持仓量</dt><dd>${signed(pair.oi_change_pct)}</dd></div></dl>
    <small>${clock(pair.start_at)} 至 ${clock(pair.end_at)} UTC</small>
  </div>`;
}

function renderDirectionalOverview() {
  const overview = dashboard?.joint_analysis?.overview || {};
  const directions = new Set(["bullish", "bearish", "mixed", "neutral"]);
  const direction = directions.has(overview.direction) ? overview.direction : "unknown";
  const directionLabel = {bullish:"偏多",bearish:"偏空",mixed:"多空分歧",neutral:"多空均衡",unknown:"方向待确认"}[direction];
  if (!currentSnapshot(dashboard)) return "";
  const timestamp = dashboard?.data_timestamp;
  const parsedAt = timestamp ? Date.parse(timestamp) : NaN;
  const clock = Number.isFinite(parsedAt)
    ? new Date(parsedAt).toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC")
    : "快照时间待更新";
  const source = dashboard?.options?.charts?.strike_surface?.metadata?.primary_provider;
  const skew = dashboard?.options?.metrics?.skew_25d || {};
  const deltaSource = dashboard?.data_quality?.greeks_coverage?.effective_delta_source || skew.delta_source;
  const deltaNote = ["model_estimate", "mixed"].includes(deltaSource) ? "Delta 估算" : "";
  const fallbackAxes = [
    ["futures", "期货 / 永续"], ["options", "期权方向"],
    ["key_levels", "关键价位"], ["hedge_cost", "波动与保护"],
  ].map(([id, title]) => ({ id, title, conclusion: "数据待确认", available: false }));
  const axes = Array.isArray(overview.axes) && overview.axes.length ? overview.axes : fallbackAxes;
  const optionsOnly = axes.find((a)=>a.id === "options")?.available && !axes.find((a)=>a.id === "futures")?.available && !axes.find((a)=>a.id === "key_levels")?.available;
  const visibleDirection = optionsOnly && ["bullish","bearish"].includes(direction) ? `期权${directionLabel}` : directionLabel;
  const cautions = overview.cautions || [];
  const termStates = dashboard?.joint_analysis?.options_direction?.term_states || {};
  const bands = Object.keys(termStates).map(maturityBandLabel).join(" / ");
  return `
    <section class="card btc-direction-overview" aria-labelledby="btc-direction-title" data-direction="${direction}" data-coverage="${escapeHtml(overview.coverage || "unavailable")}">
      <header class="btc-direction-header">
        <div class="btc-direction-main">
          <div class="btc-direction-verdict">
            <h2 id="btc-direction-title">${escapeHtml(visibleDirection)}</h2>
          </div>
          <p class="btc-direction-scope">期货 / 永续 · 标准到期日期权${bands ? `（${escapeHtml(bands)}）` : ""}${source ? ` · ${escapeHtml(source)}` : ""}${deltaNote ? ` · ${escapeHtml(deltaNote)}` : ""}</p>
        </div>
        <div class="btc-direction-actions">

          <small>${escapeHtml(clock)}</small>
        </div>
      </header>
      <div class="btc-direction-axes">
        ${axes.map((axis) => {
          const readings = axis.id === "futures" ? priceOiReadings() : "";
          const conclusion = axis.id === "hedge_cost" && axis.available ? protectionCostText() : axis.conclusion;
          return `<article class="btc-direction-axis" data-axis="${escapeHtml(axis.id)}" data-available="${Boolean(axis.available)}">
            <h3>${escapeHtml(axis.title)}</h3>${readings || `<p>${escapeHtml(conclusion)}</p>`}
          </article>`;
        }).join("")}
      </div>
      ${cautions.length ? `<div class="btc-direction-notes">${cautions.map((text) => `<span><b>留意</b>${escapeHtml(text)}</span>`).join("")}</div>` : ""}
    </section>
  `;
}

function selectOptions(values, selected, labeler = (value) => value) {
  return values.map((value) => `
    <option value="${escapeHtml(value)}" ${value === selected ? "selected" : ""}>
      ${escapeHtml(labeler(value))}
    </option>
  `).join("");
}

function scopeControl(id, label, value, text, data = "") {
  return `<label class="btc-scope-control"><span>${escapeHtml(label)}</span>
    <button class="dropdown" data-dropdown-id="${id}" data-dropdown-size="compact"
      ${data} type="button" aria-label="${escapeHtml(label)}" aria-haspopup="listbox" aria-expanded="false">
      <span class="dropdown-label">${escapeHtml(text || value || "暂无可用到期日")}</span>
      <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4"/></svg></span>
    </button></label>`;
}

function chartScopeControls(chartId, riskView) {
  const key = chartViewKey(chartId, riskView);
  if (chartId === "strike_surface") return scopeControl("btc-strike-range", "行权价范围",
    filters.strikeRangePct, filters.strikeRangePct === "all" ? "全部" : `±${filters.strikeRangePct}%`);
  if (!(key in HISTORY_WINDOWS)) return "";
  const scope = chartHistoryScope(key);
  if (scope.values.length < 2) return "";
  const id = chartId === "leverage_pressure_timeline" ? "btc-window" : `btc-window-${key}`;
  return scopeControl(id, "历史窗口", chartWindows[key], WINDOW_LABELS[chartWindows[key]],
    `data-btc-chart-window="${key}"`);
}

function scopedChartSource(chartId, riskView) {
  const chart = allCharts()[chartId];
  return riskView && chart ? { ...chart,
    datasets: (chart.datasets || []).filter((series) => datasetVisibleInRiskView(series.label, riskView)),
  } : chart;
}

function chartHistoryScope(key) {
  const view = Object.keys(RISK_CHART_VIEWS).find((name) => key === `options_risk_premium_history-${name}`);
  const chart = scopedChartSource(view ? "options_risk_premium_history" : key, view);
  return historyWindowState(chart, {
    selected: chartWindows[key], asOf: historyAsOf(chart, dashboard?.data_timestamp || dashboard?.generated_at),
  });
}

function optionsScopeControls() {
  const expiry = currentSnapshot(dashboard) && (dashboard?.selection?.selected_expiry || dashboard?.selection?.effective_expiry
    || dashboard?.maturity_selection?.expiry || "");
  const date = Date.parse(expiry), clock = Date.parse(dashboard?.data_timestamp);
  const days = Number.isFinite(date) && Number.isFinite(clock)
    ? Math.max(0, Math.ceil((date - clock) / 86400000)) : null;
  return `<div class="btc-options-controls">${scopeControl("btc-selected-expiry", "标准到期日",
    filters.selectedExpiry, filters.selectedExpiry)}
    <span class="btc-options-context">${expiry ? `当前图表 ${escapeHtml(expiry)}${days !== null ? ` · 剩余 ${days} 天` : ""}` : ""}</span>
    <span id="btc-options-status" role="status" aria-live="polite" hidden></span></div>`;
}

function projectedChart(chartId, riskView = null) {
  const key = chartViewKey(chartId, riskView);
  if (key in HISTORY_WINDOWS) chartWindows[key] = chartHistoryScope(key).selected;
  const chart = scopedChartSource(chartId, riskView);
  return projectBtcChart(chart, {
    window: chartWindows[key], asOf: historyAsOf(chart, dashboard?.data_timestamp || dashboard?.generated_at),
    trimEmptyEdges: Boolean(riskView) || chartId === "key_levels_history",
    ...(chartId === "strike_surface" ? {
      strikeRangePct: filters.strikeRangePct, spotPrice: dashboard?.hedge_context?.spot_price,
    } : {}),
  });
}

function chartSignature(chartId, riskView) {
  return JSON.stringify([projectedChart(chartId, riskView),
    chartId === "key_levels_history" ? dashboard?.options?.maturity_ladder : null]);
}

function mountBtcChartDropdowns() {
  dropdownInstances.forEach((dropdown) => dropdown.destroy());
  dropdownInstances = [];
  const configs = [
    { id: "btc-maturity-bucket", key: "maturityBucket", values: ["30D", "60D", "90D"] },
    { id: "btc-selected-expiry", key: "selectedExpiry", values: [...new Set([
      filters.selectedExpiry, ...(dashboard?.options?.standard_expiries || dashboard?.options?.expiries || []),
    ].filter(Boolean))] },
    { id: "btc-strike-range", key: "strikeRangePct", values: ["10", "20", "30", "50", "all"],
      label: (v) => v === "all" ? "全部" : `±${v}%`, local: true },
    ...[...document.querySelectorAll("[data-btc-chart-window]")].map((root) => ({
      id: root.dataset.dropdownId, chartKey: root.dataset.btcChartWindow,
      values: chartHistoryScope(root.dataset.btcChartWindow).values,
      label: (v) => WINDOW_LABELS[v], local: true,
    })),
  ];
  configs.forEach((cfg) => {
    const root = document.querySelector(`[data-dropdown-id="${cfg.id}"]`);
    if (!root) return;
    dropdownInstances.push(mountDropdown(root, {
      items: cfg.values.map((v) => ({ value: v, label: cfg.label?.(v) || v })),
      value: cfg.chartKey ? chartWindows[cfg.chartKey] : filters[cfg.key],
      onChange: (value) => {
        if (cfg.chartKey) chartWindows[cfg.chartKey] = value;
        else filters[cfg.key] = value;
        if (cfg.local) {
          const view = Object.keys(RISK_CHART_VIEWS).find((name) =>
            cfg.chartKey === `options_risk_premium_history-${name}`) || null;
          renderLocalChart(view ? "options_risk_premium_history" : cfg.chartKey || "strike_surface", view, cfg.id);
          return;
        }
        const status = document.getElementById("btc-options-status");
        if (status) { status.hidden = false; status.textContent = `正在读取 ${value}`; }
        const section = document.querySelector('[data-chart-section="options"]');
        section?.setAttribute("aria-busy", "true");
        section?.querySelectorAll(".btc-chart-card canvas, .btc-maturity-table-wrap").forEach(node => { node.hidden = true; });
        loadDashboard({ swr: false, filterChange: true }).catch((error) => {
          if (error?.name === "AbortError") return;
          snapshotRecoveryRequired = true;
          showError(error);
        });
      },
    }));
  });
}

function renderLocalChart(chartId, riskView, controlId) {
  const selector = `[data-chart-id="${chartId}"]${riskView ? `[data-risk-chart-view="${riskView}"]` : ""}`;
  const oldCard = document.querySelector(selector);
  if (!oldCard) return;
  const control = oldCard.querySelector(`[data-dropdown-id="${controlId}"]`);
  const top = control?.getBoundingClientRect().top, scrollTop = window.scrollY;
  const span = Number(oldCard.className.match(/btc-card-span-(\d+)/)?.[1]) || 12;
  const density = oldCard.className.match(/btc-chart-density-(\S+)/)?.[1] || "standard";
  const template = document.createElement("template");
  template.innerHTML = chartCard(chartId, { span, density }, riskView);
  dropdownInstances.forEach((dropdown) => dropdown.destroy());
  dropdownInstances = [];
  destroyChart(`btc-derivatives-${chartViewKey(chartId, riskView)}`);
  const nextCard = template.content.firstElementChild;
  oldCard.replaceWith(nextCard);
  mountBtcChartDropdowns();
  const nextControl = nextCard.querySelector(`[data-dropdown-id="${controlId}"]`);
  nextControl?.focus({ preventScroll: true });
  window.scrollTo({ top: scrollTop + (top != null && nextControl ? nextControl.getBoundingClientRect().top - top : 0), behavior: "instant" });
  const epoch = pageEpoch;
  scheduleChartBuild(() => {
    if (pageMounted && epoch === pageEpoch && nextCard.isConnected) renderSingleChart(chartId, riskView);
  });
}

function renderDecisionCards() {
  const blocks = dashboard?.joint_analysis?.inference_blocks || [];
  const block = (id) => blocks.find((item) => item.id === id) || {};
  const apiCards = dashboard?.cards || [];
  const cards = apiCards.length
    ? apiCards.map((card) => {
        const context = card.id === "market_state" && block("futures").tone === "data_insufficient"
          ? block("futures") : card;
        return { ...card, implication: displayImplication(context) };
      })
    : [
        {
          id: "market_state",
          label: "当前衍生品状态",
          state: block("futures").tone || "neutral",
          confidence: block("futures").confidence || dashboard?.joint_analysis?.confidence || "low",
          conclusion: block("futures").conclusion || "当前数据不足以形成清晰判断",
          basis: block("futures").basis || [],
          implication: displayImplication(block("futures")),
        },
        {
          id: "primary_risk",
          label: "主要风险",
          state: block("options").tone || "neutral",
          confidence: block("options").confidence || dashboard?.joint_analysis?.confidence || "low",
          conclusion: block("options").conclusion || "当前风险方向尚不清晰",
          basis: [...(block("options").basis || []), ...(block("key_levels").basis || [])],
          implication: [displayImplication(block("options")), displayImplication(block("key_levels"))].filter(Boolean).join(" "),
        },
        {
          id: "strategy_implication",
          label: "策略含义",
          state: block("hedge_cost").tone || "neutral",
          confidence: block("hedge_cost").confidence || dashboard?.joint_analysis?.confidence || "low",
          conclusion: block("hedge_cost").conclusion || "保护成本尚待观察",
          basis: block("hedge_cost").basis || [],
          implication: displayImplication(block("hedge_cost")),
        },
      ];
  return `
    <section class="btc-decision-grid" aria-label="衍生品结论">
      ${cards.map((card) => {
        return `
        <article class="card btc-decision-card" data-card-id="${escapeHtml(card.id)}" data-state="${escapeHtml(card.state)}">
          <div class="btc-card-kicker">
            <span>${knowledgeTooltip(DECISION_CARD_TERM[card.id] || card.id, "tone-neutral", escapeHtml(card.label))}</span>
            <b>${escapeHtml(confidenceLabel(card.confidence))}</b>
          </div>
          ${card.id === "market_state" && dashboard?.joint_analysis?.range_state && dashboard.joint_analysis.range_state !== "NONE"
            ? `<p class="btc-market-state-label">${escapeHtml(card.market_state_label || rangeStateLabel(dashboard.joint_analysis))}</p>`
            : ""}
          <h2>${escapeHtml(card.conclusion || card.summary)}</h2>
          <p class="btc-decision-label">依据</p>
          <div class="btc-evidence-chips">
            ${(card.basis || []).slice(0, 5).map((item) => `<span>${escapeHtml(item)}</span>`).join("") || "<span>暂无有效依据</span>"}
          </div>
        </article>`;
      }).join("")}
    </section>
  `;
}

function inferenceBlock(id) {
  return (dashboard?.joint_analysis?.inference_blocks || []).find((block) => block.id === id) || {};
}

function displayImplication(block) {
  // Availability stays visible through its concise state label. Internal
  // missing-data reasoning remains in the API rather than the page/drawer.
  if (block?.tone === "data_insufficient" || block?.state === "data_insufficient") return "";
  return block?.implication || "";
}

function chartInsight(chartId, riskView = null) {
  const map = {
    leverage_pressure_timeline: "杠杆方向",
    strike_surface: "行权价分布",
    key_levels_history: "墙位迁移",
    options_risk_premium_history: RISK_CHART_VIEWS[riskView]?.insight || "期权风险",
  };
  return map[chartId] || "图表结论";
}

function chartCard(chartId, layout = {}, riskView = null) {
  if (chartId === "options_risk_premium_history" && !riskView) {
    return `<section class="btc-risk-group" aria-label="目标期限分析">
      <header class="btc-risk-group-head"><h3>期限分析</h3>${scopeControl("btc-maturity-bucket", "目标期限",
        filters.maturityBucket, filters.maturityBucket)}</header>
      <div class="btc-dashboard-grid">${Object.keys(RISK_CHART_VIEWS)
        .map((view) => chartCard(chartId, { ...layout, span: 6 }, view)).join("")}</div></section>`;
  }
  const chart = projectedChart(chartId, riskView) || {};
  const historical = chartViewKey(chartId, riskView) in HISTORY_WINDOWS;
  const coverage = historical ? historyCoverage(chart, historyAsOf(chart, dashboard?.data_timestamp || dashboard?.generated_at)) : null;
  const dataPoints = coverage ? coverage.points : Number(chart.metadata?.data_points || 0);
  const hasData = chart.status === "ok" && dataPoints > 0;
  const span = Number(layout.span) || 12;
  const density = layout.density || "standard";
  const metadata = chart.metadata || {};
  const sourceLabel = metadata.source_caption || (metadata.providers || []).join(" / ");
  const windowLabel = historical ? historyRangeLabel(coverage) : metadata.actual_window === "current"
    ? "当前横截面"
    : metadata.actual_window || "";
  const riskConfig = RISK_CHART_VIEWS[riskView];
  const currentLevels = chartId === "key_levels_history" && !hasData ? renderMaturityKeyLevelsSnapshot() : "";
  const title = currentLevels ? "当前关键价位" : riskConfig?.title || chart.title || chartId;
  const canvasSuffix = riskView ? `-${riskView}` : "";
  // 降格判定看**横轴宽度**，不是「有观测的点数」。
  //
  // 2026-11-22 回归：这里曾写成 dataPoints（historyCoverage 只数至少一条序列有值的
  // 位置），于是 4 根标签、中间有空洞的序列只数到 3 → 被误判 ≤ RISK_SNAPSHOT_POINT_LIMIT
  // 而永久降格成表格，画布再也不生成。空洞是数据事实，必须留在图上（spanGaps:false），
  // 不能因为它把整张卡降级。横轴窄（真的只有 2–3 个时点）才降格。
  const axisPoints = (chart.labels || []).length;
  const pointCount = axisPoints || dataPoints;
  const snapshotStrip = riskView && hasData
    && pointCount > 0 && pointCount <= RISK_SNAPSHOT_POINT_LIMIT
    ? renderRiskSnapshotStrip(chartId, chart, riskView, pointCount)
    : "";
  const leverage = chartId === "leverage_pressure_timeline" ? leverageAvailability(chart) : null;
  if (leverage && !leverage.oi && !leverage.funding) {
    return `<article class="card btc-chart-card btc-card-span-${span} btc-leverage-unavailable" data-chart-id="leverage_pressure_timeline">
      <div class="btc-chart-head"><h3>持仓与资金费率</h3>${chartScopeControls(chartId, riskView)}</div>
      <p>当前窗口暂无可用持仓和资金费率历史。</p></article>`;
  }
  return `
    <article class="card btc-chart-card btc-card-span-${span} btc-chart-density-${escapeHtml(density)}${riskView ? " btc-risk-chart-card" : ""}${snapshotStrip || currentLevels ? " is-snapshot" : ""}${historical && pointCount > 0 && pointCount <= SHORT_HISTORY_POINT_LIMIT ? " is-short-history" : ""}${hasData || currentLevels ? "" : " is-empty"}" data-chart-id="${escapeHtml(chartId)}"${riskView ? ` data-risk-chart-view="${escapeHtml(riskView)}"` : ""}>
      <div class="btc-chart-head">
        <div>
          <h2>${escapeHtml(title)}</h2>
          ${currentLevels ? '<small>当前到期日横截面</small>' : windowLabel ? `<small>${escapeHtml(windowLabel)} · ${number(dataPoints, 0)} 个数据点${sourceLabel ? ` · 来源 ${escapeHtml(sourceLabel)}` : ""}</small>` : ""}
        </div>
        <div class="btc-chart-head-actions">
          ${chartScopeControls(chartId, riskView)}
          ${leverage && (!leverage.oi || !leverage.funding) ? `<p class="btc-chart-insight">${leverage.oi ? "资金费率" : "持仓"}历史暂缺</p>` : ""}
          ${hasData || currentLevels ? "" : '<p class="btc-chart-insight">数据不足</p>'}
        </div>
      </div>
      ${currentLevels || snapshotStrip || `
      <div class="chart-wrap btc-chart-wrap">
        ${hasData ? `<canvas id="btc-chart-${escapeHtml(chartId)}${escapeHtml(canvasSuffix)}" aria-label="${escapeHtml(title)}" role="img"></canvas>` : `<div class="btc-chart-empty">${escapeHtml(chart.empty_reason || "暂无数据")}</div>`}
      </div>`}
    </article>
  `;
}

// UI3-DEN-002: 快照点降格视图。保持与图表完全同源的数据（labels × datasets），
// 每行一个指标，保留原有单位；点数超阈值后 chartCard 自动改回画布。
function renderRiskSnapshotStrip(chartId, chart, riskView, pointCount) {
  const datasets = (chart.datasets || [])
    .filter((dataset) => datasetVisibleInRiskView(dataset.label, riskView));
  if (!datasets.length) return "";
  const indices = (chart.labels || []).map((_, index) => index)
    .filter((index) => datasets.some((dataset) => finiteSeriesPointCount([dataset.data?.[index]]) > 0));
  const head = indices.map((index) => {
    const label = chart.labels[index], stamp = new Date(label);
    const clock = Number.isFinite(stamp.getTime()) ? stamp.toISOString().slice(0, 16).replace("T", " ") + " UTC" : String(label);
    return `<th>${escapeHtml(clock)}</th>`;
  }).join("");
  const rows = datasets.map((dataset) => {
    const cells = indices.map((index) => {
      const value = dataset.data?.[index];
      const shown = value === null || value === undefined
        ? "—"
        : formatChartValue(value, dataset.value_format || dataset.unit || "raw");
      return `<td>${escapeHtml(String(shown))}</td>`;
    }).join("");
    return `
      <tr>
        <td><strong>${escapeHtml(dataset.label)}</strong></td>
        ${cells}
      </tr>
    `;
  }).join("");
  return `
    <div class="btc-risk-snapshot">
      <div class="btc-table-wrap">
        <table class="btc-table btc-risk-snapshot-table">
          <thead><tr><th>指标</th>${head}</tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>
  `;
}

function fallbackSections() {
  return [
    { id: "summary", title: "总览", charts: ["leverage_pressure_timeline"] },
    { id: "futures", title: "期货 / 永续", charts: ["term_structure"] },
    {
      id: "options",
      title: "期权结构",
      charts: [
        "key_levels_history",
        "options_risk_premium_history",
        "strike_surface",
      ],
    },
  ];
}

function sectionInterpretation(sectionId) {
  if (sectionId === "summary") {
    return displayImplication(inferenceBlock("futures"));
  }
  if (sectionId === "options") {
    const options = inferenceBlock("options").conclusion;
    const levels = inferenceBlock("key_levels").conclusion;
    return [options, levels].filter(Boolean).join("；") || "观察期权情绪、关键价位与保护成本。";
  }
  return "";
}

function renderSummarySection() {
  const sections = dashboard?.chart_layout?.sections || fallbackSections();
  const cards = dashboard?.chart_layout?.cards || {};
  const summary = sections.find((s) => s.id === "summary");
  if (!summary) return "";
  const knownCharts = new Set(FALLBACK_CHART_IDS);
  const chartParts = (summary.charts || [])
    .filter((chartId) => knownCharts.has(chartId) && allCharts()[chartId])
    .map((chartId) => chartCard(chartId, cards[chartId]))
    .join("");
  if (!chartParts) return "";
  return `
    <section class="btc-chart-section" data-chart-section="summary">
      <div class="btc-section-heading">
        <div>
          <h2>${escapeHtml(summary.title)}</h2>
        </div>
        ${sectionInterpretation(summary.id) ? `<p>${escapeHtml(sectionInterpretation(summary.id))}</p>` : ""}
      </div>
      <div class="btc-dashboard-grid">
        ${chartParts}
      </div>
    </section>
  `;
}

function renderChartSections() {
  const sections = (dashboard?.chart_layout?.sections || fallbackSections()).filter((s) => s.id !== "summary");
  const cards = dashboard?.chart_layout?.cards || {};
  const knownCharts = new Set(FALLBACK_CHART_IDS);
  return sections.map((section) => {
    const auxParts = section.id === "futures"
      ? `${renderFuturesEvidence(dashboard?.futures?.rows || [], dashboard?.data_timestamp)}${renderFuturesTable()}`
      : "";
    const chartOrder = section.id === "options"
      ? ["key_levels_history", "strike_surface", "options_risk_premium_history"]
      : section.id === "futures" ? [] : (section.charts || []);
    const chartParts = chartOrder
      .filter((chartId) => knownCharts.has(chartId) && allCharts()[chartId])
      .map((chartId) => {
        const layout = cards[chartId] || {};
        const pairedOptionsChart = chartId === "key_levels_history" || chartId === "strike_surface";
        return chartCard(chartId, pairedOptionsChart ? { ...layout, span: 6, density: "surface" } : layout);
      })
      .join("");
    if (!auxParts && !chartParts) return "";
    return `
    <section class="btc-chart-section" data-chart-section="${escapeHtml(section.id)}">
      <div class="btc-section-heading">
        <div>
          <h2>${escapeHtml(section.title)}</h2>
        </div>
        ${section.id === "options" ? optionsScopeControls() : sectionInterpretation(section.id) ? `<p>${escapeHtml(sectionInterpretation(section.id))}</p>` : ""}
      </div>
      ${auxParts}
      <div class="btc-dashboard-grid">
        ${chartParts}
      </div>
      ${section.id === "options" ? renderMaturityLadder() : ""}
    </section>
  `;
  }).join("");
}

function renderFuturesTable() {
  return renderContractTables(dashboard?.futures?.rows || [], {
    open: futuresDetailsOpen, money, percent, venueLabel: futuresVenueLabel,
  });
}

function renderOptionChain() {
  const rows = dashboard?.options?.chain || [];
  return `
    <div class="btc-table-wrap">
      <table class="btc-table btc-option-chain">
        <thead><tr><th>Call OI</th><th>Call IV</th><th>Call Δ</th><th>行权价</th><th>Put Δ</th><th>Put IV</th><th>Put OI</th></tr></thead>
        <tbody>
          ${rows.map((row) => `
            <tr>
              <td>${number(row.call?.open_interest, 0)}</td>
              <td>${percent(row.call?.iv)}</td>
              <td>${number(row.call?.delta, 2)}</td>
              <td><strong>${optionMoney(row.strike)}</strong></td>
              <td>${number(row.put?.delta, 2)}</td>
              <td>${percent(row.put?.iv)}</td>
              <td>${number(row.put?.open_interest, 0)}</td>
            </tr>
          `).join("") || '<tr><td colspan="7">当前到期日无期权链数据</td></tr>'}
        </tbody>
      </table>
    </div>
  `;
}

function movementLabel(movement) {
  return {
    rising: "上移 ↑",
    falling: "下移 ↓",
    stable: "持平 →",
    data_insufficient: "历史不足",
  }[movement] || movement || "—";
}

function optionDirectionLabel(value) {
  return {
    UPSIDE_DEMAND: "上行需求",
    DOWNSIDE_PROTECTION: "下行保护",
    BALANCED: "方向平衡",
    TERM_DIVERGENCE: "期限分化",
    DATA_INSUFFICIENT: "待确认",
  }[value] || "状态待确认";
}

function maturityBandLabel(value) {
  return { near_term: "近月", medium_term: "中期", far_term: "远月" }[value] || "期限待确认";
}

function renderMaturityWall(row, side) {
  const prefix = side === "call" ? "call_wall" : "put_wall";
  const value = row[prefix];
  if (value === null || value === undefined) {
    return '<div class="btc-wall-cell is-insufficient"><b>—</b></div>';
  }
  const share = row[`${prefix}_concentration`];
  return `<div class="btc-wall-cell is-effective">
    <b>${optionMoney(value)}</b>
    ${share !== null && share !== undefined ? `<small>OI ${percent(share)}</small>` : ""}
  </div>`;
}

function renderMaturityLadder() {
  const rows = dashboard?.options?.maturity_ladder || [];
  const direction = dashboard?.options?.metrics?.options_direction || {};
  if (!rows.length) return "";
  return `
    <section class="card btc-maturity-ladder">
      <div class="btc-section-heading">
        <div>
          <h2>标准到期日期限矩阵</h2>
        </div>
        <p>${escapeHtml(direction.label || "期权方向数据不足")} · ${escapeHtml(protectionCostText())}</p>
      </div>
      <p class="btc-maturity-summary">${escapeHtml(direction.primary_reason || "按标准月度与季度到期日比较近远期限，不跨到期日直接累加持仓。")}</p>
      ${(direction.term_conflicts || []).length
        ? `<div class="btc-term-conflicts">${direction.term_conflicts.map((item) => `<span>${escapeHtml(item)}</span>`).join("")}</div>`
        : ""}
      <div class="btc-table-wrap btc-maturity-table-wrap" tabindex="0" aria-label="标准到期日期限矩阵，可横向滚动">
        <table class="btc-table btc-maturity-table">
          <thead><tr>
            <th>期限</th><th>到期日</th><th>DTE</th><th>方向需求</th>
            <th>Put OI 峰值</th><th>Max Pain</th><th>Call OI 峰值</th>
            <th>25D RR</th><th>ATM IV</th><th>Put保护成本</th><th>数据</th>
          </tr></thead>
          <tbody>${rows.map((row) => {
            const skew = row.skew_25d || {};
            const skewValue = skew.status === "ok" ? finiteOptionalNumber(skew.put_call_skew) : null;
            const riskReversal = skew.status === "ok" ? finiteOptionalNumber(skew.risk_reversal) : null;
            const deltaLabel = {
              mixed: "含估算Delta", model_estimate: "模型Delta", provider: "交易所Delta",
            }[skew.delta_source] || "Delta 来源待确认";
            const cost = row.protection_cost || {};
            const putLeg = cost.selection?.put;
            const putLiquidity = cost.put_liquidity_status || cost.liquidity_status;
            const costTitle = putLeg ? `${cost.provider} · ${row.expiry} · Put ${optionMoney(putLeg.strike)} · Δ ${number(putLeg.delta, 4)} · ${putLeg.delta_source === "provider" ? "交易所Delta" : "模型Delta"} · ${putLeg.price_source === "mid" ? "中间价估值" : "标记价估值"}` : "";
            const directionState = skewValue === null
              ? "DATA_INSUFFICIENT"
              : skewValue >= 0.03
              ? "DOWNSIDE_PROTECTION"
              : skewValue <= -0.03
              ? "UPSIDE_DEMAND"
              : "BALANCED";
            return `<tr>
              <td><b>${escapeHtml(maturityBandLabel(row.maturity_band))}</b><small>${row.cycle === "QUARTERLY" ? "季度" : "月度"}</small></td>
              <td>${escapeHtml(row.expiry)}</td>
              <td>${number(row.dte, 0)}</td>
              <td><span class="btc-term-state" data-state="${escapeHtml(directionState)}">${escapeHtml(optionDirectionLabel(directionState))}</span></td>
              <td>${renderMaturityWall(row, "put")}</td>
              <td class="btc-max-pain">${optionMoney(row.max_pain)}</td>
              <td>${renderMaturityWall(row, "call")}</td>
              <td>${riskReversal === null ? "—" : percent(riskReversal)}${riskReversal === null ? "" : `<small>${escapeHtml(deltaLabel)}</small>`}</td>
              <td>${percent(row.atm_iv)}</td>
              <td${costTitle ? ` title="${escapeHtml(costTitle)}"` : ""}>${percent(cost.put_protection_cost_pct)}${cost.put_protection_cost_pct != null && ["usable", "degraded"].includes(putLiquidity) ? `<small>${escapeHtml(putLiquidity === "usable" ? "流动性可用" : "流动性降级")}</small>` : ""}</td>
              <td>${escapeHtml(row.data_status === "ok" ? "可用" : "部分可用")}${row.term_oi_share == null ? "" : `<small>期限 OI ${percent(row.term_oi_share)}</small>`}</td>
            </tr>`;
          }).join("")}</tbody>
        </table>
      </div>
    </section>
  `;
}

function renderMaturityKeyLevelsSnapshot() {
  // Published current observations remain useful even without a migration history.
  const rows = (dashboard?.options?.maturity_ladder || []).filter((row) =>
    [row.put_wall, row.max_pain, row.call_wall].some((value) => finiteOptionalNumber(value) > 0));
  if (!rows.length) return "";
  return `<div class="btc-table-wrap btc-current-key-levels" data-current-key-levels>
    <table class="btc-table"><thead><tr><th>到期日</th><th>Put OI 峰值</th><th>Max Pain</th><th>Call OI 峰值</th></tr></thead>
      <tbody>${rows.map((row) => `<tr><td>${escapeHtml(row.expiry)}</td><td>${optionMoney(row.put_wall)}</td><td>${optionMoney(row.max_pain)}</td><td>${optionMoney(row.call_wall)}</td></tr>`).join("")}</tbody>
    </table></div>`;
}

function setAuditGroupCollapsed(collapsed) {
  isAuditGroupCollapsed = Boolean(collapsed);
  const group = document.querySelector(".btc-audit-group");
  const button = group?.querySelector(".btc-audit-toggle");
  const body = group?.querySelector("#btc-audit-body");

  group?.classList.toggle("is-collapsed", isAuditGroupCollapsed);
  setDisclosureState(button, !isAuditGroupCollapsed);
  if (body) body.hidden = isAuditGroupCollapsed;
}

function renderAuditGroup() {
  const analysis = dashboard?.joint_analysis || {};
  const blocks = analysis.inference_blocks || [];
  const inferenceTiles = blocks.map((block) => `
    <article class="btc-evidence-tile" data-tone="${escapeHtml(block.tone || "neutral")}">
      <header>
        <span class="btc-tone-chip" data-tone="${escapeHtml(block.tone || "neutral")}">${escapeHtml(block.title || "证据")}</span>
        ${confidenceChip(block.confidence)}
      </header>
      <h3>${escapeHtml(block.conclusion || "当前数据不足以形成清晰判断")}</h3>
      <p class="btc-evidence-basis"><strong>依据</strong>${escapeHtml((block.basis || []).join("；") || "暂无有效依据")}</p>
      ${displayImplication(block) ? `<p><strong>影响</strong>${escapeHtml(displayImplication(block))}</p>` : ""}
    </article>
  `).join("");
  return `
    <section class="btc-bottom-group btc-audit-group${isAuditGroupCollapsed ? " is-collapsed" : ""}">
      <div class="btc-section-heading">
        <div><h2>指标状态 · 多空证据</h2></div>
        ${renderDisclosureToggle({
          controls: "btc-audit-body",
          expanded: !isAuditGroupCollapsed,
          expandLabel: "展开明细",
          collapseLabel: "收起明细",
          className: "btc-audit-toggle",
        })}
      </div>
      <div id="btc-audit-body" class="btc-bottom-group-body" ${isAuditGroupCollapsed ? "hidden" : ""}>
        <div class="btc-evidence-grid">
          ${inferenceTiles}
        </div>
        ${(analysis.conflicts || []).map((item) => `<p class="btc-warning">${escapeHtml(item)}</p>`).join("")}
      </div>
    </section>
  `;
}

function sourceConnectivity(status) {
  const value = String(status || "unknown");
  if (value === "ok" || value === "healthy") return "ok";
  if (value === "degraded") return "degraded";
  if (value === "circuit_open") return "circuit_open";
  if (value === "failed") return "failed";
  return "unknown";
}

// Keep the footer at the same four-cell density as the gold allocation ledger.
// Provider-level health is preserved, but related venues are summarized into
// decision-friendly domains so the footer remains a compact status strip.
const PROVIDER_LABELS = {
  deribit: "Deribit",
  okx: "OKX",
  bybit: "Bybit",
  binance_futures: "Binance",
  bitget: "Bitget",
  hyperliquid: "Hyperliquid",
};

function governanceProviderItem(label, entry, { snapshot = false } = {}) {
  const state = entry?.state || "missing";
  return {
    label,
    value: entry?.value || "未配置",
    detail: entry?.detail ?? "—",
    state,
    slot: snapshot ? "snapshot" : undefined,
  };
}

function summarizeProviderGroup(items, { emptyValue = "尚未接入" } = {}) {
  const providers = Array.isArray(items) ? items : [];
  const ready = providers.filter((item) => sourceConnectivity(item?.status) === "ok");
  const degraded = providers.filter((item) => sourceConnectivity(item?.status) === "degraded");
  const endpointSuccess = providers.reduce((sum, item) => sum + Number(item?.endpoint_success || 0), 0);
  const endpointTotal = providers.reduce((sum, item) => sum + Number(item?.endpoint_total || 0), 0);
  const state = providers.length === 0
    ? "missing"
    : ready.length === providers.length
      ? "fresh"
      : ready.length || degraded.length
        ? "degraded"
        : "missing";
  const value = providers.length === 0
    ? emptyValue
    : ready.length === providers.length
      ? "已就绪"
      : ready.length
        ? `${ready.length}/${providers.length} 平台可用`
        : degraded.length
          ? "受限可用"
          : "暂不可用";
  const venueNames = providers.map((item) => PROVIDER_LABELS[item?.provider] || item?.provider || "未知源");
  const endpointText = endpointTotal ? `${endpointSuccess}/${endpointTotal} 端点` : "端点统计待补齐";
  return { state, value, detail: `${venueNames.join(" / ")} · ${endpointText}` };
}

function renderGovernanceGroup() {
  const quality = dashboard?.data_quality || {};
  const providers = dashboard?.source_status || quality.providers || [];
  const snapshotState = dashboard?.snapshot_state || quality.mode || "data_insufficient";

  const optionsProviders = providers.filter((item) => item?.provider === "deribit");
  const perpetualProviders = providers.filter((item) => item?.provider !== "deribit");
  const optionSummary = summarizeProviderGroup(optionsProviders);
  const perpetualSummary = summarizeProviderGroup(perpetualProviders);
  const endpointSuccess = providers.reduce((sum, item) => sum + Number(item?.endpoint_success || 0), 0);
  const endpointTotal = providers.reduce((sum, item) => sum + Number(item?.endpoint_total || 0), 0);
  const coverageState = endpointTotal === 0
    ? "missing"
    : endpointSuccess === endpointTotal
      ? "fresh"
      : endpointSuccess > 0
        ? "degraded"
        : "missing";
  const snapshotAt = dashboard?.data_timestamp;
  const snapReady = snapshotState === "live" || snapshotState === "healthy" || snapshotState === "ok";
  const snapshotItem = governanceProviderItem("快照时间", {
    value: snapshotAt ? formatSnapshotTime(snapshotAt) : "时间待确认",
    // UI3-COPY-002: 新旧程度统一走 core/freshness.js 的 TTL→措辞映射。
    detail: snapshotAt ? snapshotFreshnessDetail(snapshotAt) : "",
    state: snapshotAt ? (snapReady ? "fresh" : "degraded") : "missing",
  }, { snapshot: true });

  const readyCount = providers.filter((item) => sourceConnectivity(item.status) === "ok").length;
  const totalCount = providers.length;

  return renderGovernanceLedger({
    variant: "btc",
    readyCount,
    totalCount: providers.length,
    items: [
      governanceProviderItem("期权行情", optionSummary),
      governanceProviderItem("永续合约", perpetualSummary),
      governanceProviderItem("接口覆盖", {
        value: endpointTotal ? `${endpointSuccess}/${endpointTotal} 端点` : "等待统计",
        detail: `${providers.length} 个数据源已配置`,
        state: coverageState,
      }),
      snapshotItem,
    ],
  });
}

function renderPageShell(banner = "", freshness = "") {
  return `
    <div class="btc-derivatives-page">
      <div class="workbench-page-layout btc-workbench-layout">
        <div class="workbench-primary btc-workbench-primary">
          ${banner}
          ${freshness ? `<p class="btc-operation-status workbench-recovery-note" role="status">${escapeHtml(freshness)}</p>` : ""}
          ${renderDirectionalOverview()}
          <div class="btc-layout-row btc-layout-row--overview btc-workbench-overview">
            <div class="btc-workbench-chart">${renderSummarySection()}</div>
          </div>
          <div class="btc-layout-row btc-layout-row--charts">
            ${renderChartSections()}
          </div>
          ${renderAuditGroup()}
          <details class="btc-governance-disclosure"><summary>数据来源与核验详情</summary>${renderGovernanceGroup()}</details>
        </div>
      </div>
    </div>
  `;
}

function clearRetiredInspection() {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("inspect")) return;
  url.searchParams.delete("inspect");
  window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
}

// The page has no metric inspector. Keep only responsive chart observation and
// clean retired deep links without discarding unrelated query/hash/history state.
function mountBtcWorkbench(root) {
  if (!root) return;
  chartResizeObserver?.disconnect();
  interactionController?.abort();
  interactionController = new AbortController();
  const { signal } = interactionController;
  mountFuturesEvidence(root, dashboard?.futures?.rows || [], dashboard?.data_timestamp, signal);
  clearRetiredInspection();
  const path = window.location.pathname;
  window.addEventListener("popstate", () => {
    if (window.location.pathname === path) clearRetiredInspection();
  }, { signal });
  chartResizeObserver = observeChartsForPage(
    root.querySelector(".btc-workbench-primary"), "btc-derivatives-", { signal },
  );
}

function datasetVisibleInRiskView(label, riskView) {
  return !riskView || Boolean(RISK_CHART_VIEWS[riskView]?.labels.has(label));
}

function axesForRiskView(axes, riskView) {
  const allowed = RISK_CHART_VIEWS[riskView]?.axes;
  if (!allowed) return axes || {};
  return Object.fromEntries(
    Object.entries(axes || {}).filter(([axisId]) => allowed.has(axisId)),
  );
}

function percentageChartAxes(axes) {
  // IV contains fractional rates, just like the percent datasets.
  // Keep domains/data in source units; only project their visible tick labels.
  return Object.fromEntries(Object.entries(axes).map(([id, spec]) => [
    id,
    spec.unit === "iv" && !spec.value_format
      ? { ...spec, value_format: "percent" }
      : spec,
  ]));
}

function percentageTooltipLabel(context) {
  if (context.dataset.valueFormat !== "percent") {
    return window.Chart.defaults.plugins.tooltip.callbacks.label.call(this, context);
  }
  const label = context.dataset.label;
  return `${label ? `${label}: ` : ""}${formatChartValue(context.parsed.y, "percent")}`;
}

function annotationsForRiskView(annotations, riskView) {
  if (!riskView) return annotations || [];
  // Method/source transitions are audit evidence. Do not repeat dozens of
  // long labels over the analytical plot; keep only meaningful baselines.
  return riskView === "sentiment"
    ? (annotations || []).filter((item) => item.type === "horizontalLine")
    : [];
}

function interpolateChartLabel(start, end, ratio) {
  const startDate = new Date(start);
  const endDate = new Date(end);
  if (!Number.isNaN(startDate.getTime()) && !Number.isNaN(endDate.getTime())) {
    return new Date(
      startDate.getTime() + (endDate.getTime() - startDate.getTime()) * ratio,
    ).toISOString();
  }
  return `${start} / ${end}`;
}

export function expandFundingZeroCrossings(labels, datasets) {
  const funding = (datasets || []).find((dataset) => dataset.label === "Funding Z");
  if (!funding) return { labels: labels || [], datasets: datasets || [] };
  const expandedLabels = [];
  const expandedData = (datasets || []).map(() => []);
  (labels || []).forEach((label, index) => {
    expandedLabels.push(label);
    datasets.forEach((dataset, datasetIndex) => {
      expandedData[datasetIndex].push(dataset.data?.[index] ?? null);
    });
    if (index >= labels.length - 1) return;
    const start = Number(funding.data?.[index]);
    const end = Number(funding.data?.[index + 1]);
    if (!Number.isFinite(start) || !Number.isFinite(end) || start * end >= 0) return;
    const ratio = Math.abs(start) / (Math.abs(start) + Math.abs(end));
    expandedLabels.push(interpolateChartLabel(label, labels[index + 1], ratio));
    datasets.forEach((dataset, datasetIndex) => {
      const left = Number(dataset.data?.[index]);
      const right = Number(dataset.data?.[index + 1]);
      expandedData[datasetIndex].push(
        dataset.label === "Funding Z"
          ? 0
          : Number.isFinite(left) && Number.isFinite(right)
            ? left + (right - left) * ratio
            : null,
      );
    });
  });
  return {
    labels: expandedLabels,
    datasets: datasets.map((dataset, index) => ({ ...dataset, data: expandedData[index] })),
  };
}

export function splitFundingZSeries(values) {
  return {
    positive: (values || []).map((value) => {
      const numeric = Number(value);
      return Number.isFinite(numeric) && numeric >= 0 ? numeric : null;
    }),
    negative: (values || []).map((value) => {
      const numeric = Number(value);
      return Number.isFinite(numeric) && numeric <= 0 ? numeric : null;
    }),
  };
}

function finiteSeriesPointCount(values) {
  return (values || []).reduce((count, value) => {
    if (value === null || value === undefined || value === "") return count;
    return Number.isFinite(Number(value)) ? count + 1 : count;
  }, 0);
}

// 2026-07-27: build the standard-expiry anchor list that the wall-
// migration chart uses to overlay per-row markers on the same canvas.
// Each row of maturity_ladder becomes one anchor with a vertical
// dashed line and three dots (put_wall / max_pain / call_wall). The
// anchor's x value matches the chart's x-axis labels: if the labels
// are ISO strings we convert the row.expiry date to a comparable
// timestamp; if they are epoch ms we do the same conversion.
function buildMaturityExpiryAnchors(chartLabels) {
  const rows = dashboard?.options?.maturity_ladder || [];
  if (!rows.length || !Array.isArray(chartLabels) || !chartLabels.length) return [];
  const labelSample = chartLabels.find((value) => value !== null && value !== undefined && value !== "");
  const labelsAreEpochMs = typeof labelSample === "number" && labelSample > 1e11;
  const labelsAreIso = typeof labelSample === "string" && /\d{4}-\d{2}-\d{2}/.test(labelSample);
  return rows
    .map((row) => {
      const ts = parseMaturityExpiryTs(row.expiry, labelsAreEpochMs);
      if (!Number.isFinite(ts)) return null;
      return {
        ts,
        label: row.dte != null ? `${row.dte}D` : String(row.expiry || ""),
        put_wall: row.put_wall,
        max_pain: row.max_pain,
        call_wall: row.call_wall,
      };
    })
    .filter(Boolean);
}

function parseMaturityExpiryTs(expiry, labelsAreEpochMs) {
  if (!expiry) return NaN;
  const text = String(expiry);
  const match = text.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!match) return NaN;
  const [, y, m, d] = match;
  const utc = Date.UTC(Number(y), Number(m) - 1, Number(d));
  if (!labelsAreEpochMs) {
    return labelsAreIsoToUtc(text);
  }
  return utc;
}

function labelsAreIsoToUtc(text) {
  const match = text.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!match) return NaN;
  const [, y, m, d] = match;
  return `${y}-${m}-${d}T00:00:00Z`;
}

function renderSingleChart(chartId, riskView = null) {
  const chart = projectedChart(chartId, riskView);
  if (!chart || chart.status !== "ok" || Number(chart.metadata?.data_points || 0) <= 0) return;
  const canvas = document.getElementById(`btc-chart-${chartId}${riskView ? `-${riskView}` : ""}`);
  if (!canvas) return;
  const nativeHistory = hasHistoryContract(chart);
  const expanded = nativeHistory
    ? { labels: chart.labels || [], datasets: chart.datasets || [] }
    : expandFundingZeroCrossings(chart.labels || [], chart.datasets || []);
  const datasets = expanded.datasets
    .filter((dataset) => chartId !== "leverage_pressure_timeline"
      || !leverageAvailability(chart).rawFunding || dataset.label !== "Funding Z")
    .filter((dataset) => datasetVisibleInRiskView(dataset.label, riskView))
    .filter((dataset) => !nativeHistory || finiteSeriesPointCount(dataset.data) > 0)
    .flatMap((dataset, index) => {
    const color = getSeriesColor(
      dataset.label,
      FALLBACK_PALETTE_LABELS[index % FALLBACK_PALETTE_LABELS.length],
    );
    const extra = {
      yAxisID: dataset.y_axis_id || "y",
      valueFormat: dataset.value_format,
      unit: dataset.unit,
      observedAt: dataset.observed_at,
      ...(nativeHistory ? { spanGaps: false } : {}),
      ...(dataset.style || {}),
    };
    if (dataset.chart_type !== "bar" && finiteSeriesPointCount(dataset.data) === 1) {
      extra.pointRadius = Math.max(Number(extra.pointRadius) || 0, 4);
      extra.pointHoverRadius = Math.max(Number(extra.pointHoverRadius) || 0, 6);
      extra.pointHitRadius = Math.max(Number(extra.pointHitRadius) || 0, 18);
    }
    if (dataset.chart_type !== "bar" && finiteSeriesPointCount(dataset.data) > 1 && finiteSeriesPointCount(dataset.data) <= 3) {
      extra.pointRadius = Math.max(Number(extra.pointRadius) || 0, 3);
      extra.pointHoverRadius = Math.max(Number(extra.pointHoverRadius) || 0, 5);
    }
    const label = dataset.display_label || dataset.label;
    const rendered = dataset.chart_type === "bar"
      ? barDataset(label, dataset.data, color, extra)
      : lineDataset(label, dataset.data, color, extra);
    if (nativeHistory || dataset.label !== "Funding Z") return [rendered];
    const split = splitFundingZSeries(dataset.data);
    const positive = lineDataset(dataset.label, split.positive, color, {
      ...extra,
      borderDash: [],
      spanGaps: false,
    });
    const negative = lineDataset(dataset.label, split.negative, color, {
      ...extra,
      borderDash: [6, 4],
      spanGaps: false,
    });
    negative.fundingZLegendDuplicate = true;
    positive._fundingZSibling = [positive, negative];
    negative._fundingZSibling = [positive, negative];
    positive._fundingZSiblingRef = positive;
    negative._fundingZSiblingRef = negative;
    return [positive, negative];
    });
  // Resolve the actual datasetIndex assigned by flatMap → Chart.js so the
  // legend.onClick hook can flip both Funding Z siblings together.
  datasets.forEach((entry, datasetIndex) => {
    entry.__index = datasetIndex;
  });
  const legendFilter = (item, data) =>
    !data.datasets[item.datasetIndex]?.fundingZLegendDuplicate;
  const annotations = annotationsForRiskView(chart.annotations, riskView);
  let axes = percentageChartAxes(axesForRiskView(chart.axes, riskView));
  if (nativeHistory) {
    const active = new Set(datasets.map((dataset) => dataset.yAxisID));
    axes = Object.fromEntries(Object.entries(axes).filter(([id]) => active.has(id)));
    if (axes.y_oi) axes.y_oi = { ...axes.y_oi, display_ticks: true };
  }
  const historyOptions = historyChartOptions(chart, expanded.labels, axes);
  renderChart(`btc-derivatives-${chartId}${riskView ? `-${riskView}` : ""}`, canvas, {
    type: chart.type === "mixed" ? "line" : chart.type,
    axes,
    annotations,
    data: { labels: expanded.labels, datasets },
    expiryAnchors: chartId === "key_levels_history" ? buildMaturityExpiryAnchors(expanded.labels) : [],
    options: {
      scales: {
        ...historyOptions.scales,
        ...(chart.metadata?.quantity_currency === "BTC" && axes.y_oi
          ? { y_oi: { title: { display: true, text: "BTC" } } } : {}),
        ...(expanded.labels.length === 1
          ? { x: { ...historyOptions.scales?.x, offset: true } } : {}),
      },
      plugins: {
        tooltip: { callbacks: { label: percentageTooltipLabel } },
        ...historyOptions.plugins,
        legend: {
          labels: {
            filter: legendFilter,
          },
          // 2026-07-25: Funding Z is split into positive/negative
          // datasets; the legend filter only hides the duplicate
          // label, but a click on the visible entry would otherwise
          // only toggle the positive dataset, leaving the dashed
          // negative line still drawn. We override onClick so the
          // sibling is flipped in lock-step.
          onClick(e, legendItem, legend) {
            const chart = legend.chart;
            const ds = chart.data.datasets[legendItem.datasetIndex];
            if (ds && ds._fundingZSibling && ds._fundingZSibling.length > 1) {
              const siblings = ds._fundingZSibling;
              // If any sibling is currently visible, the user's intent
              // on clicking the legend entry is to hide the line. If all
              // are already hidden, the intent is to show it again.
              const anyVisible = siblings.some(
                (sibling) => sibling.__index !== undefined
                  && chart.isDatasetVisible(sibling.__index),
              );
              const next = !anyVisible;
              for (const sibling of siblings) {
                if (sibling.__index !== undefined) {
                  chart.setDatasetVisibility(sibling.__index, next);
                }
              }
              chart.update();
              return;
            }
            // Default Chart.js click: toggle just this dataset.
            const idx = legendItem.datasetIndex;
            if (typeof idx !== "number") return;
            chart.setDatasetVisibility(idx, !chart.isDatasetVisible(idx));
            chart.update();
          },
        },
      },
    },
  });
  canvasSignatures.set(canvas, chartSignature(chartId, riskView));
}

function renderCharts() {
  const revision = renderRevision, epoch = pageEpoch;
  document.querySelectorAll(".btc-chart-card canvas").forEach((canvas) => {
    const card = canvas.closest("[data-chart-id]");
    const id = card.dataset.chartId, view = card.dataset.riskChartView || null;
    if (canvasSignatures.get(canvas) === chartSignature(id, view)) return;
    scheduleChartBuild(() => {
      if (!pageMounted || epoch !== pageEpoch || revision !== renderRevision || !canvas.isConnected) return;
      renderSingleChart(id, view);
    });
  });
}

function revealInitialDashboard() {
  if (initialDashboardRevealPlayed) return;
  const page = document.querySelector(".btc-derivatives-page");
  if (!page) return;
  // The router can only reveal the lightweight loading shell because this
  // page resolves its dashboard asynchronously. Reveal the semantic sections
  // after Chart.js has drawn so a cold load and a fast cache hit share the
  // same skeleton-to-content handoff without replaying on filter changes.
  revealStagger(page);
  initialDashboardRevealPlayed = true;
}

// UI3-PERF-001 (2026-10-02): cold-cache warming shell. The hero alone left
// ~1400px of unexplained silence for several seconds on a cold cache. The
// shell names the three evidence groups the rebuild actually gathers, says
// the wait is bounded, and uses the shared shimmer skeleton language —
// no fake percentages, no fake completion.
function renderWarmingShell(banner = "") {
  const stages = [
    { label: "期货与永续证据", hint: "价格/持仓状态 · 资金费率 · 基差" },
    { label: "期权链证据", hint: "IV · 偏度 · 标准到期日墙位" },
    { label: "保护成本", hint: "恒定期限 Put 成本与历史分位" },
  ];
  return `
    <div class="btc-derivatives-page">
      ${banner}
      <section class="card btc-warming-panel" role="status" aria-live="polite" aria-label="衍生品快照正在准备中">
        <h2>正在更新 BTC 衍生品</h2>
        <div class="btc-warming-stages">
          ${stages.map((stage) => `
            <div class="btc-warming-stage">
              <div class="btc-warming-stage-head">
                <strong>${escapeHtml(stage.label)}</strong>
                <em>准备中</em>
              </div>
              <small>${escapeHtml(stage.hint)}</small>
              <span class="shimmer-bar"></span>
              <span class="shimmer-bar"></span>
            </div>
          `).join("")}
        </div>
      </section>
    </div>
  `;
}


function bindEvents() {
  document.querySelector("[data-futures-details]")?.addEventListener("toggle", (event) => {
    futuresDetailsOpen = event.currentTarget.open;
  }, { signal: interactionController?.signal });
  mountBtcChartDropdowns();
  document.querySelector(".btc-audit-toggle")?.addEventListener("click", () => {
    setAuditGroupCollapsed(!isAuditGroupCollapsed);
  }, { signal: interactionController?.signal });

}

function handleLoadError(error) {
  if (error?.name !== "AbortError") {
    showError(error);
  }
}

async function waitForRefreshJob(receipt, signal) {
  if (!receipt?.job_id) return receipt;
  let state = receipt;
  for (let attempt = 0; attempt < 80; attempt += 1) {
    if (state.status === "success") return state;
    if (state.status === "failed" || state.status === "missing") {
      throw new Error(state.error || "刷新任务失败");
    }
    const delay = Math.max(250, Number(state.poll_after_ms) || 750);
    await new Promise((resolve, reject) => {
      const onAbort = () => {
        clearTimeout(timer);
        reject(new DOMException("Aborted", "AbortError"));
      };
      const timer = setTimeout(() => {
        signal?.removeEventListener("abort", onAbort);
        resolve();
      }, delay);
      if (signal?.aborted) onAbort();
      else signal?.addEventListener("abort", onAbort, { once: true });
    });
    state = await api.getRefreshJob(receipt.job_id, { signal });
  }
  throw new Error("刷新任务等待超时");
}

function showError(error) {
  console.warn("btc derivatives page request failed", error);
  if (!pageMounted) return;
  hideDashboard(false);
}

function hideDashboard(working) {
  renderRevision += 1;
  interactionController?.abort();
  chartResizeObserver?.disconnect();
  dropdownInstances.forEach((dropdown) => dropdown.destroy());
  dropdownInstances = [];
  destroyChartsForPage("btc-derivatives-");
  dashboard = null;
  dashboardScopeKey = null;
  setRoot(working ? renderWarmingShell() :
    '<div class="btc-derivatives-page"><section class="card btc-warming-panel" role="status">暂无可展示的衍生品数据，恢复后将自动显示。</section></div>');
}

// Reuse unchanged charts only after validating the new response.
async function renderCurrentDashboard({ banner = "", freshness = "", optionStatus = "", sync = true, anchorId = null } = {}) {
  if (!pageMounted) return;
  const epoch = pageEpoch, revision = ++renderRevision;
  if (sync) syncFiltersFromDashboard();
  const pageRoot = document.getElementById("page-root");
  const previous = pageRoot.querySelector(".btc-workbench-layout");
  const focusId = anchorId || document.activeElement?.dataset?.dropdownId;
  const anchor = focusId ? pageRoot.querySelector(`[data-dropdown-id="${focusId}"]`) : null;
  const anchorTop = anchor?.getBoundingClientRect().top;
  const scrollTop = window.scrollY;
  const oldMaturity = pageRoot.querySelector(".btc-maturity-table-wrap");
  const maturityScroll = oldMaturity ? { top: oldMaturity.scrollTop, left: oldMaturity.scrollLeft } : null;
  const contractScroll = [...pageRoot.querySelectorAll("[data-futures-product]")].map((group) => {
    const table = group.querySelector(".btc-table-wrap");
    return { product: group.dataset.futuresProduct, top: table.scrollTop, left: table.scrollLeft };
  });
  const governanceOpen = pageRoot.querySelector(".btc-governance-disclosure")?.open;
  const detailFocus = ["[data-futures-details] > summary", ".btc-governance-disclosure > summary", ".btc-audit-toggle"]
    .find((selector) => document.activeElement?.matches(selector));
  if (previous) {
    dropdownInstances.forEach((dropdown) => dropdown.destroy());
    dropdownInstances = [];
    const template = document.createElement("template");
    template.innerHTML = renderPageShell(banner, freshness);
    // Moving an unchanged canvas preserves Chart identity and legend state.
    // Destroy only charts whose published input or local display scope changed.
    for (const oldCanvas of pageRoot.querySelectorAll(".btc-chart-card canvas")) {
      const card = oldCanvas.closest("[data-chart-id]");
      const id = card.dataset.chartId, view = card.dataset.riskChartView || null;
      const nextCanvas = template.content.querySelector(`#${oldCanvas.id}`);
      if (nextCanvas && canvasSignatures.get(oldCanvas) === chartSignature(id, view)) {
        nextCanvas.replaceWith(oldCanvas);
      } else destroyChart(`btc-derivatives-${chartViewKey(id, view)}`);
    }
    pageRoot.replaceChildren(template.content);
  } else {
    destroyChartsForPage("btc-derivatives-");
    setRoot(renderPageShell(banner, freshness), { pageTransition: true });
  }
  mountBtcWorkbench(pageRoot);
  bindEvents();
  for (const position of contractScroll) {
    const table = pageRoot.querySelector(`[data-futures-product="${position.product}"] .btc-table-wrap`);
    if (table) { table.scrollTop = position.top; table.scrollLeft = position.left; }
  }
  const maturity = pageRoot.querySelector(".btc-maturity-table-wrap");
  if (maturity && maturityScroll) {
    maturity.scrollTop = maturityScroll.top;
    maturity.scrollLeft = maturityScroll.left;
  }
  if (previous) pageRoot.querySelector(".btc-governance-disclosure").open = Boolean(governanceOpen);
  if (detailFocus) pageRoot.querySelector(detailFocus)?.focus({ preventScroll: true });
  const status = document.getElementById("btc-options-status");
  if (status && optionStatus) { status.hidden = false; status.textContent = optionStatus; }
  renderCharts();
  if (previous) {
    const nextFocus = focusId ? pageRoot.querySelector(`[data-dropdown-id="${focusId}"]`) : null;
    nextFocus?.focus({ preventScroll: true });
    const delta = anchorTop != null && nextFocus ? nextFocus.getBoundingClientRect().top - anchorTop : 0;
    window.scrollTo({ top: scrollTop + delta, behavior: "instant" });
  }
  await hydrateKnowledgeTooltips(pageRoot);
  if (!pageMounted || epoch !== pageEpoch || revision !== renderRevision) return;
  revealInitialDashboard();
}

async function loadDashboard({ refresh = false, swr = true, filterChange = false } = {}) {
  requestController?.abort();
  const controller = new AbortController();
  requestController = controller;
  loadingRequest = controller;
  document.getElementById("page-root")?.setAttribute("data-btc-fetch-state", "reading");
  const requestedScope = JSON.stringify(dashboardQuery());
  try {
  const ensureCurrent = () => {
    if (controller.signal.aborted || requestController !== controller) throw new DOMException("Page request superseded", "AbortError");
  };
  // A mounted, valid publication may stay in place during a quiet read.
  // On entry or a new scope there is no verified data for this screen yet.
  const staleWhileRevalidate = Boolean(dashboard) && !refresh && swr &&
    dashboardScopeKey === requestedScope && Boolean(document.querySelector(".btc-workbench-layout"));
  if (!staleWhileRevalidate && !filterChange &&
      !document.querySelector(".btc-derivatives-page [role=status]")) hideDashboard(true);
  let nextDashboard = dashboard;
  if (refresh) {
    autoRefreshAttempted = true;
    const receipt = await api.refreshBtcDerivativesDashboard(
      dashboardQuery(),
      { signal: controller.signal },
    );
    await waitForRefreshJob(receipt, controller.signal);
    nextDashboard = await api.getBtcDerivativesDashboard(
      dashboardQuery(),
      { signal: controller.signal, force: true },
    );
  } else {
    nextDashboard = await api.getBtcDerivativesDashboard(
      dashboardQuery(),
      { signal: controller.signal, force: true },
    );
    ensureCurrent();
    // Auto-fetch when initial read returns data_insufficient (matches analysis.js
    // pattern for the technical indicator page). Only attempt once per page load
    // to avoid loops; later reads remain bounded and follow the published state.
    if (!filterChange && !currentSnapshot(nextDashboard) && !autoRefreshAttempted && !hasUsableDashboard(dashboard)) {
      autoRefreshAttempted = true;
      if (!document.querySelector(".btc-warming-stages")) hideDashboard(true);
      try {
        const receipt = await api.refreshBtcDerivativesDashboard(
          dashboardQuery(),
          { signal: controller.signal },
        );
        await waitForRefreshJob(receipt, controller.signal);
        nextDashboard = await api.getBtcDerivativesDashboard(
          dashboardQuery(),
          { signal: controller.signal, force: true },
        );
      } catch (refreshError) {
        if (refreshError?.name !== "AbortError") {
          console.warn("btc-derivatives:auto-refresh:failed", refreshError);
        }
      }
    }
  }
  ensureCurrent();
  // A failed response can still contain old chart arrays and conclusions.
  // Only an actually empty no-data envelope may render empty filter controls.
  if (nextDashboard?.snapshot_state === "data_insufficient") {
    // Retain navigation and titles only. Never pass failed OHLC/series through
    // to the chart builders, even when the provider kept previous values.
    const emptyCharts = (section) => Object.fromEntries(Object.entries(section?.charts || {})
      .map(([id, chart]) => [id, { title: chart?.title, status: "empty", labels: [], datasets: [] }]));
    nextDashboard = {
      snapshot_state: "data_insufficient",
      futures: { charts: emptyCharts(nextDashboard.futures) },
      selection: { selected_expiry: filters.selectedExpiry, maturity_bucket: filters.maturityBucket },
      options: { charts: emptyCharts(nextDashboard.options), standard_expiries: dashboard?.options?.standard_expiries || dashboard?.options?.expiries || [] },
    };
  } else if (!currentSnapshot(nextDashboard)) {
    snapshotRecoveryRequired = true;
    hideDashboard(false);
    return;
  }
  snapshotRecoveryRequired = !hasUsableDashboard(nextDashboard);
  if (!snapshotRecoveryRequired) {
    snapshotRecoveryAttempts = 0;
    autoRefreshAttempted = true;
  }
  // 同一发布时间且返回内容相同才跳过重绘；读取投影可能因旧值到期而变化。
  const unchanged = staleWhileRevalidate
    && dashboardScopeKey === requestedScope
    && nextDashboard
    && dashboard
    && nextDashboard.generated_at
    && nextDashboard.generated_at === dashboard.generated_at
    // Read-time retention expiry and field recovery can change a read view
    // without creating a new publication. Compare the actual returned content.
    && JSON.stringify(nextDashboard) === JSON.stringify(dashboard);
  if (unchanged) {
    dashboard = nextDashboard;
    document.querySelector(".btc-operation-status")?.remove();
    return;
  }
  // Empty replies can carry a new generated_at on every recovery read.
  // Compare the visible projection, not that transport clock: unchanged
  // empty content must not destroy an open dropdown or its keyboard focus.
  const sameEmptyScope = staleWhileRevalidate && !filterChange
    && dashboardScopeKey === requestedScope && snapshotRecoveryRequired
    && !hasUsableDashboard(dashboard)
    && document.querySelector(".btc-workbench-layout");
  const emptyNotice = "暂无可展示的衍生品数据，恢复后将自动显示。";
  const previousEmptyView = sameEmptyScope ? renderPageShell("", emptyNotice) : null;
  dashboard = nextDashboard;
  if (sameEmptyScope && previousEmptyView === renderPageShell("", emptyNotice)) return;
  await renderCurrentDashboard({ freshness: snapshotRecoveryRequired
    ? "暂无可展示的衍生品数据，恢复后将自动显示。"
    : refresh ? "衍生品快照已刷新" : "" });
  ensureCurrent();
  dashboardScopeKey = JSON.stringify(dashboardQuery());
  } catch (error) {
    if (error?.name !== "AbortError" && !filterChange) snapshotRecoveryRequired = true;
    throw error;
  } finally {
    if (loadingRequest === controller) {
      loadingRequest = null;
      if (pageMounted) document.getElementById("page-root")?.setAttribute("data-btc-fetch-state", "idle");
      if (pageMounted) { clearAutoRefresh(); scheduleAutoRefresh(); }
    }
  }
}

export async function renderBtcDerivatives({ commands } = {}) {
  clearRetiredInspection();
  pageEpoch += 1;
  pageMounted = true;
  const lifecycle = new AbortController();
  window.addEventListener("online", () => { clearAutoRefresh(); scheduleAutoRefresh(0); }, {signal:lifecycle.signal});

  commands?.register({ id: "btc:focus-window", label: "聚焦 BTC 时间窗口", enabled: () => Boolean(document.querySelector('[data-dropdown-id="btc-window"]')), run: () => document.querySelector('[data-dropdown-id="btc-window"]')?.focus() });
  commands?.register({ id: "btc:focus-maturity", label: "聚焦标准到期日期限矩阵", enabled: () => Boolean(document.querySelector(".btc-maturity-table-wrap")), run: () => document.querySelector(".btc-maturity-table-wrap")?.focus() });
  dashboard = null;
  dashboardScopeKey = null;
  autoRefreshAttempted = false;
  initialDashboardRevealPlayed = false;
  isAuditGroupCollapsed = true;
  futuresDetailsOpen = false;
  if (!pageGuideFab) {
    pageGuideFab = mountPageGuide("btc-derivatives");
  }
  const ready = loadDashboard().catch((error) => {
    if (error?.name !== "AbortError") showError(error);
  });
  scheduleAutoRefresh();
  return {
    ready,
    unmount() {
      lifecycle.abort();
      if (loadingRequest && dashboard) syncFiltersFromDashboard();
      pageMounted = false;
      document.getElementById("page-root")?.removeAttribute("data-btc-fetch-state");
      pageEpoch += 1;
      clearAutoRefresh();
      if (pageGuideFab) {
        pageGuideFab.unmount();
        pageGuideFab = null;
      }
      requestController?.abort();
      dropdownInstances.forEach((dropdown) => dropdown.destroy());
      dropdownInstances = [];
      interactionController?.abort();
      interactionController = null;
      chartResizeObserver?.disconnect();
      chartResizeObserver = null;
      destroyChartsForPage("btc-derivatives-");
    },
    pause() {
      clearAutoRefresh();
    },
    resume() {
      scheduleAutoRefresh();
    },
  };
}

function clearAutoRefresh() {
  if (autoRefreshTimer) {
    clearTimeout(autoRefreshTimer);
    autoRefreshTimer = null;
  }
}

function scheduleAutoRefresh(immediateDelay = null) {
  if (autoRefreshTimer || !pageMounted) return;
  const epoch = pageEpoch;
  const recovering = snapshotRecoveryRequired || !hasUsableDashboard(dashboard);
  // Recovery only re-reads published snapshots; it never repeats live POSTs.
  const delay = immediateDelay ?? (recovering ? Math.min(60000, 5000 * 2 ** Math.min(snapshotRecoveryAttempts, 4)) : AUTO_REFRESH_MS);
  autoRefreshTimer = setTimeout(async () => {
    autoRefreshTimer = null;
    if (loadingRequest || (typeof document !== "undefined" && document.hidden)) {
      scheduleAutoRefresh();
      return;
    }
    try {
      if (recovering) snapshotRecoveryAttempts += 1;
      await loadDashboard();
    } catch (error) {
      if (error?.name !== "AbortError") {
        if (pageMounted && epoch === pageEpoch) showError(error);
        console.warn("btc-derivatives:auto-refresh", error);
      }
    } finally {
      if (pageMounted && epoch === pageEpoch) scheduleAutoRefresh();
    }
  }, delay);
}
