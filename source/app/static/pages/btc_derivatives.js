import { api } from "../core/api.js";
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
import { snapshotFreshnessDetail } from "../core/freshness.js";
import { mountPageGuide } from "../ui/pageGuideFab.js";
import { mountDropdown } from "../ui/dropdown.js";
import { renderDisclosureToggle, setDisclosureState } from "../ui/disclosure.js";
import { createWorkbenchState } from "../core/workbenchState.js?v=operator-core-1";
import { mountWorkbenchUrlState } from "../core/workbenchUrlState.js";
import { mountInspector } from "../ui/inspector.js?v=operator-core-1";
import {
  animateStateChange,
  animateValueChange,
  markWorkbenchRelations,
} from "../ui/semanticMotion.js?v=operator-core-1";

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
  "term_structure",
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
let initialDashboardRevealPlayed = false;
let pageGuideFab = null;
let hedgePlan = null;
let isHedgePlannerCollapsed = true;
let isAuditGroupCollapsed = true;
let workbenchState = null;
let workbenchUrl = null;
let inspector = null;
let interactionController = null;
let workbenchUnsubscribe = null;
let chartResizeObserver = null;
let previousWorkbenchValues = new Map();
const inspectionRegistry = new Map();

const DATASET_INSPECTION_MAP = Object.freeze({
  "Funding Z": { key: "funding", title: "资金费率", impact: "反映永续合约拥挤与杠杆持仓成本。" },
  Funding: { key: "funding", title: "资金费率", impact: "反映永续合约拥挤与杠杆持仓成本。" },
  Basis: { key: "basis", title: "期现基差", impact: "反映期货溢价、需求和持仓成本。" },
  "年化 Basis": { key: "basis", title: "年化基差", impact: "反映期限结构与期货需求。" },
  "聚合 OI": { key: "open-interest", title: "聚合持仓 OI", impact: "反映杠杆资金规模与拥挤程度。" },
  "25D Skew": { key: "skew", title: "25D Skew", impact: "反映看跌与看涨保护需求的相对强弱。" },
  "Call Wall": { key: "call-wall", title: "Call Wall", impact: "作为上方关键行权价证据。" },
  "Put Wall": { key: "put-wall", title: "Put Wall", impact: "作为下方关键行权价证据。" },
  "Call 保护成本": { key: "protection-cost", title: "Call 保护成本", impact: "影响上行保护与对冲成本。" },
  "Put 保护成本": { key: "protection-cost", title: "Put 保护成本", impact: "影响下行保护与对冲成本。" },
  "借记价差成本": { key: "protection-cost", title: "借记价差成本", impact: "影响有限风险保护方案的预算边界。" },
});

function latestFinite(values) {
  for (let index = (values || []).length - 1; index >= 0; index -= 1) {
    const value = Number(values[index]);
    if (Number.isFinite(value)) return value;
  }
  return null;
}

function normalizedTone(value) {
  const key = String(value || "").toLowerCase();
  if (["bullish", "long", "positive", "up"].includes(key)) return "bullish";
  if (["bearish", "short", "negative", "down"].includes(key)) return "bearish";
  return "neutral";
}

function btcSourceRows() {
  return (dashboard?.source_status || dashboard?.data_quality?.providers || []).map((source) => {
    const connectivity = sourceConnectivity(source.status);
    return {
      name: source.venue || source.provider || source.name || "数据源",
      status: connectivity === "ok" ? "live" : connectivity === "degraded" ? "degraded" : "unavailable",
      updatedAt: source.updated_at || source.timestamp || null,
    };
  });
}

function btcSourcesForProviders(providers = []) {
  const rows = btcSourceRows();
  if (!providers.length) return rows;
  return providers.map((provider) => {
    const providerId = (value) => {
      const key = String(value || "").toLowerCase();
      return ({ binance: "binance_futures", "binance futures": "binance_futures" })[key] || key;
    };
    const key = providerId(provider);
    const matched = rows.find((row) => providerId(row.name) === key);
    return matched || { name: String(provider), status: "unavailable", updatedAt: null };
  });
}

function inspectionAttrs(item) {
  if (!item?.id) return "";
  inspectionRegistry.set(item.id, item);
  return `data-workbench-id="${escapeHtml(item.id)}" data-workbench-selectable tabindex="0" role="button" aria-label="查看 ${escapeHtml(item.title)} 的上下文"`;
}

function datasetInspection(chartId, chartPayload, dataset) {
  const mapping = DATASET_INSPECTION_MAP[dataset?.label];
  if (!mapping) return null;
  const currentValue = latestFinite(dataset.data);
  const id = `btc:metric:${mapping.key}`;
  const providers = chartPayload?.metadata?.providers || [];
  const item = {
    id,
    type: "derivatives-metric",
    title: mapping.title,
    current: currentValue === null ? null : {
      label: dataset.label,
      value: number(currentValue, Math.abs(currentValue) < 1 ? 4 : 2),
      unit: dataset.unit || "",
    },
    interpretation: chartInsight(chartId),
    evidence: Number(chartPayload?.metadata?.data_points || dataset.data?.length || 0) > 0 ? [{
      id: `${id}:series`,
      label: chartPayload?.title || chartId,
      value: `${chartPayload?.metadata?.data_points || dataset.data?.length || 0} 个数据点`,
      relatedIds: [`btc:chart:${chartId}`],
    }] : [],
    impacts: [{ label: "研究影响", summary: mapping.impact }],
    sources: btcSourcesForProviders(providers),
    updatedAt: dashboard?.data_timestamp || dashboard?.generated_at || null,
    relatedIds: [`btc:chart:${chartId}`, `btc:evidence:${mapping.key}`],
  };
  inspectionRegistry.set(id, item);
  return item;
}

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
// 2026-07-25: the wall-migration chart (and the rest of the
// dashboard) age every minute, but the page had no auto-refresh —
// users would leave the tab open across a session and see stale
// labels frozen at first load. Drive a cheap cache-first reload
// every AUTO_REFRESH_MS so the chart catches up without manual
// clicks. Manual "刷新" still uses refresh=true (job+force); this
// loop is read-only and aborts cleanly on unmount/pause.
const AUTO_REFRESH_MS = 1_800_000;
let autoRefreshTimer = null;
let filters = {
  window: "",
  expiryMode: "fixed",
  maturityBucket: "60D",
  selectedExpiry: "",
  strikeRangePct: "30",
};

const WINDOW_LABELS = {
  "": "各图默认窗口",
  "30D": "短期 30D",
  "90D": "中期 90D",
  "180D": "长期 180D",
  "365D": "全年 365D",
};

function number(value, digits = 2) {
  return value === null || value === undefined
    ? "—"
    : formatNumber(Number(value), digits);
}

function percent(value, digits = 2) {
  const numeric = Number(value);
  return Number.isFinite(numeric) ? `${formatNumber(numeric * 100, digits)}%` : "—";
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

function dashboardQuery() {
  return { ...filters };
}

function allCharts() {
  // 2026-07-23: filter out the legacy per-venue cross-section chart id
  // because it is no longer rendered as a <canvas>; it is replaced by
  // renderFuturesTable() + the standalone aggregate_oi_90d chart. The
  // payload still exists in the API response (for any non-page consumer
  // such as test_btc_derivatives_chart_consolidation.py) but the page
  // does not iterate it as a canvas chart any more.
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
    window: selection.window || "",
    expiryMode,
    maturityBucket: selection.maturity_bucket || "60D",
    selectedExpiry: selection.selected_expiry
      || selection.effective_expiry
      || dashboard?.maturity_selection?.expiry
      || expiries[0]
      || "",
    strikeRangePct: selection.strike_range_pct || "30",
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

function heroMarketVerdict() {
  if (!dashboard) {
    // UI3-PERF-001: warming copy must state what is being prepared and that
    // the wait is bounded — silence reads as "the page is broken".
    return "正在读取衍生品快照：等待期货、期权与保护成本三组证据；首次构建通常需要数秒，完成后自动展示。";
  }
  const blocks = dashboard?.joint_analysis?.inference_blocks || [];
  const block = (id) => blocks.find((item) => item.id === id) || {};
  const futures = block("futures");
  const options = block("options");
  const hedge = block("hedge_cost");
  const state = dashboard?.snapshot_state || dashboard?.data_quality?.mode;
  if (state === "data_insufficient") {
    return "数据不足，暂不能形成可靠多空判定；先等待真实期货、期权链与保护成本快照。";
  }
  const main = futures.conclusion || options.conclusion || "多空暂不明朗";
  const second = hedge.conclusion && hedge.conclusion !== "保护成本尚待观察"
    ? `，${hedge.conclusion}`
    : "";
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
          <button class="primary-button compact" id="btc-refresh" type="button">刷新衍生品快照</button>
          ${freshness ? `<small class="btc-refresh-freshness">${escapeHtml(freshness)}</small>` : ""}
        </div>
      </div>
    </section>
    ${banner}
  `;
}

function selectOptions(values, selected, labeler = (value) => value) {
  return values.map((value) => `
    <option value="${escapeHtml(value)}" ${value === selected ? "selected" : ""}>
      ${escapeHtml(labeler(value))}
    </option>
  `).join("");
}

function renderChartToolbar() {
  const expiries = dashboard?.options?.standard_expiries || dashboard?.options?.expiries || [];
  const maturity = dashboard?.maturity_selection || {};
  const sourceText = (maturity.interpolation_sources || [])
    .map((item) => `${item.expiry}（DTE ${item.dte}）`).join(" / ");
return `
    <form class="card btc-chart-toolbar" id="btc-chart-controls">
      <label>
        <span>时间窗口</span>
        <button class="dropdown"
                data-dropdown-id="btc-window"
                data-dropdown-size="compact"
                data-btc-field="window"
                type="button"
                aria-haspopup="listbox"
                aria-expanded="false">
          <span class="dropdown-icon" data-slot="icon" hidden></span>
          <span class="dropdown-label">${escapeHtml(WINDOW_LABELS[filters.window] || "各图默认窗口")}</span>
          <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
        </button>
        <input type="hidden" name="window" value="${escapeHtml(filters.window)}" data-btc-hidden="window" />
      </label>
      <label>
        <span>到期模式</span>
        <div class="dropdown btc-locked-control" aria-label="到期模式：固定到期日">
          <span class="dropdown-label">固定到期日</span>
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M5.25 7V5.5a2.75 2.75 0 0 1 5.5 0V7m-6.5 0h7.5v6h-7.5z" fill="none" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </div>
        <input type="hidden" name="expiry_mode" value="fixed" data-btc-hidden="expiry_mode" />
      </label>
      <label>
        <span>期限桶</span>
        <button class="dropdown"
                data-dropdown-id="btc-maturity-bucket"
                data-dropdown-size="compact"
                data-btc-field="maturity_bucket"
                type="button"
                aria-haspopup="listbox"
                aria-expanded="false">
          <span class="dropdown-icon" data-slot="icon" hidden></span>
          <span class="dropdown-label">${escapeHtml(filters.maturityBucket)}</span>
          <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
        </button>
        <input type="hidden" name="maturity_bucket" value="${escapeHtml(filters.maturityBucket)}" data-btc-hidden="maturity_bucket" />
      </label>
      <label>
        <span>${filters.expiryMode === "fixed" ? "标准到期日" : "恒定期限来源"}</span>
        <button class="dropdown"
                data-dropdown-id="btc-selected-expiry"
                data-dropdown-size="compact"
                data-btc-field="selected_expiry"
                type="button"
                aria-haspopup="listbox"
                aria-expanded="false"
                ${filters.expiryMode === "fixed" ? "" : "disabled"}>
          <span class="dropdown-icon" data-slot="icon" hidden></span>
          <span class="dropdown-label">${escapeHtml(filters.selectedExpiry || "未选")}</span>
          <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
        </button>
        <input type="hidden" name="selected_expiry" value="${escapeHtml(filters.selectedExpiry)}" data-btc-hidden="selected_expiry" />
        ${filters.expiryMode === "constant_maturity"
          ? `<small class="btc-expiry-source">${escapeHtml(sourceText || "等待标准到期日数据")}</small>`
          : ""}
      </label>
      <label>
        <span>行权价范围</span>
        <button class="dropdown"
                data-dropdown-id="btc-strike-range"
                data-dropdown-size="compact"
                data-btc-field="strike_range_pct"
                type="button"
                aria-haspopup="listbox"
                aria-expanded="false">
          <span class="dropdown-icon" data-slot="icon" hidden></span>
          <span class="dropdown-label">${escapeHtml(filters.strikeRangePct === "all" ? "全部" : "±" + filters.strikeRangePct + "%")}</span>
          <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
        </button>
        <input type="hidden" name="strike_range_pct" value="${escapeHtml(filters.strikeRangePct)}" data-btc-hidden="strike_range_pct" />
      </label>
    </form>
  `;
}

function mountBtcChartDropdowns() {
  const fieldConfigs = [
    {
      id: "btc-window",
      field: "window",
      filterKey: "window",
      values: ["", "30D", "90D", "180D", "365D"],
      label: (v) => WINDOW_LABELS[v] || "各图默认窗口",
      placeholder: "各图默认窗口",
    },
    {
      id: "btc-maturity-bucket",
      field: "maturity_bucket",
      filterKey: "maturityBucket",
      values: ["30D", "60D", "90D"],
      label: (v) => v,
      placeholder: "60D",
    },
    {
      id: "btc-selected-expiry",
      field: "selected_expiry",
      filterKey: "selectedExpiry",
      values: Array.from(new Set([
        filters.selectedExpiry,
        ...(dashboard?.options?.standard_expiries || dashboard?.options?.expiries || []),
      ].filter(Boolean))),
      label: (v) => v,
      placeholder: "暂无可用到期日",
    },
    {
      id: "btc-strike-range",
      field: "strike_range_pct",
      filterKey: "strikeRangePct",
      values: ["10", "20", "30", "50", "all"],
      label: (v) => (v === "all" ? "全部" : `±${v}%`),
      placeholder: "±30%",
    },
  ];
  fieldConfigs.forEach((cfg) => {
    const root = document.querySelector(`.dropdown[data-dropdown-id="${cfg.id}"]`);
    if (!root) return;
    mountDropdown(root, {
      items: cfg.values.map((v) => ({ value: String(v), label: cfg.label(v) })),
      value: String(filters[cfg.filterKey] ?? ""),
      placeholder: cfg.placeholder,
      onChange: (v) => {
        const hidden = document.querySelector(`input[data-btc-hidden="${cfg.field}"]`);
        if (hidden) hidden.value = v;
        // re-use existing form-change handler
        const form = document.getElementById("btc-chart-controls");
        if (form) updateFiltersFromControls(form);
        // 筛选变更目标快照与内存快照不同，禁用 SWR 立即重绘，
        // 避免表单被旧筛选值短暂弹回。
        loadDashboard({ swr: false }).catch(handleLoadError);
      },
    });
  });
}

function mountBtcHedgeDropdowns() {
  const hedgeConfigs = [
    {
      id: "btc-hedge-portfolio-type",
      field: "portfolio_type",
      values: ["short_grid", "long_grid", "spot_only", "neutral_grid"],
      labels: { short_grid: "空网格", long_grid: "多网格", spot_only: "现货", neutral_grid: "中性网格" },
      default: "short_grid",
    },
    {
      id: "btc-hedge-preferred-expiry",
      field: "preferred_expiry_bucket",
      values: ["30D", "60D", "90D"],
      labels: { "30D": "30D", "60D": "60D", "90D": "90D" },
      default: "60D",
    },
    {
      id: "btc-hedge-allow-debit-spread",
      field: "allow_debit_spread",
      values: ["true", "false"],
      labels: { "true": "允许", "false": "不使用" },
      default: "true",
    },
  ];
  hedgeConfigs.forEach((cfg) => {
    const root = document.querySelector(`.dropdown[data-dropdown-id="${cfg.id}"]`);
    if (!root) return;
    mountDropdown(root, {
      items: cfg.values.map((v) => ({ value: v, label: cfg.labels[v] })),
      value: cfg.default,
      placeholder: "请选择",
      onChange: (v) => {
        const hidden = document.querySelector(`input[data-btc-hedge-hidden="${cfg.field}"]`);
        if (hidden) hidden.value = v;
        if (cfg.field === "portfolio_type") {
          updateHedgeFormForPortfolioType(v);
        }
      },
    });
  });
}

function renderDecisionCards() {
  const blocks = dashboard?.joint_analysis?.inference_blocks || [];
  const block = (id) => blocks.find((item) => item.id === id) || {};
  const apiCards = dashboard?.cards || [];
  const cards = apiCards.length
    ? apiCards.map((card) => ({ ...card, _inspectionAvailable: true }))
    : [
        {
          id: "market_state",
          label: "当前衍生品状态",
          state: block("futures").tone || "neutral",
          confidence: block("futures").confidence || dashboard?.joint_analysis?.confidence || "low",
          conclusion: block("futures").conclusion || "当前数据不足以形成清晰判断",
          basis: block("futures").basis || [],
          implication: block("futures").implication || "等待更多有效数据。",
          _inspectionAvailable: Boolean(block("futures").conclusion),
        },
        {
          id: "primary_risk",
          label: "主要风险",
          state: block("options").tone || "neutral",
          confidence: block("options").confidence || dashboard?.joint_analysis?.confidence || "low",
          conclusion: block("options").conclusion || "当前风险方向尚不清晰",
          basis: [...(block("options").basis || []), ...(block("key_levels").basis || [])],
          implication: [block("options").implication, block("key_levels").implication].filter(Boolean).join(" ") || "等待更多有效数据。",
          _inspectionAvailable: Boolean(block("options").conclusion || block("key_levels").conclusion),
        },
        {
          id: "strategy_implication",
          label: "策略含义",
          state: block("hedge_cost").tone || "neutral",
          confidence: block("hedge_cost").confidence || dashboard?.joint_analysis?.confidence || "low",
          conclusion: block("hedge_cost").conclusion || "保护成本尚待观察",
          basis: block("hedge_cost").basis || [],
          implication: block("hedge_cost").implication || "等待更多有效数据。",
          _inspectionAvailable: Boolean(block("hedge_cost").conclusion),
        },
      ];
  return `
    <section class="btc-decision-grid" aria-label="衍生品结论">
      ${cards.map((card) => {
        const inspection = {
          id: `btc:decision:${card.id}`,
          type: "derivatives-decision",
          title: card.label,
          current: { label: "当前判断", value: card.conclusion || card.summary, marketTone: normalizedTone(card.state) },
          interpretation: card.implication || "等待更多有效数据。",
          evidence: (card.basis || []).slice(0, 5).map((basis, index) => ({
            id: `btc:decision:${card.id}:basis:${index}`,
            label: "依据",
            value: basis,
          })),
          impacts: [{ label: "衍生品结论", summary: card.implication || "等待更多有效数据。", marketTone: normalizedTone(card.state) }],
          sources: btcSourceRows(),
          updatedAt: dashboard?.data_timestamp || dashboard?.generated_at || null,
          relatedIds: card.id === "market_state"
            ? ["btc:metric:funding", "btc:metric:basis", "btc:metric:open-interest"]
            : card.id === "primary_risk"
              ? ["btc:metric:skew", "btc:metric:call-wall", "btc:metric:put-wall"]
              : ["btc:metric:protection-cost"],
        };
        return `
        <article class="card btc-decision-card" data-card-id="${escapeHtml(card.id)}" data-state="${escapeHtml(card.state)}" ${card._inspectionAvailable ? inspectionAttrs(inspection) : ""}>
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
    return Object.keys(RISK_CHART_VIEWS)
      .map((view) => chartCard(chartId, { ...layout, span: 6 }, view))
      .join("");
  }
  const chart = allCharts()[chartId] || {};
  const hasData = chart.status === "ok" && Number(chart.metadata?.data_points || 0) > 0;
  const span = Number(layout.span) || 12;
  const density = layout.density || "standard";
  const metadata = chart.metadata || {};
  const sourceLabel = (metadata.providers || []).join(" / ");
  const windowLabel = metadata.actual_window === "current"
    ? "当前横截面"
    : metadata.actual_window || "";
  const riskConfig = RISK_CHART_VIEWS[riskView];
  const title = riskConfig?.title || chart.title || chartId;
  const canvasSuffix = riskView ? `-${riskView}` : "";
  const pointCount = Array.isArray(chart.labels) ? chart.labels.length : 0;
  const snapshotStrip = riskView && hasData
    && pointCount > 0 && pointCount <= RISK_SNAPSHOT_POINT_LIMIT
    ? renderRiskSnapshotStrip(chartId, chart, riskView, pointCount)
    : "";
  return `
    <article class="card btc-chart-card btc-card-span-${span} btc-chart-density-${escapeHtml(density)}${riskView ? " btc-risk-chart-card" : ""}${snapshotStrip ? " is-snapshot" : ""}${hasData ? "" : " is-empty"}" data-chart-id="${escapeHtml(chartId)}" data-workbench-id="btc:chart:${escapeHtml(chartId)}"${riskView ? ` data-risk-chart-view="${escapeHtml(riskView)}"` : ""}>
      <div class="btc-chart-head">
        <div>
          <p class="eyebrow">图表</p>
          <h2>${escapeHtml(title)}</h2>
          ${windowLabel ? `<small>${escapeHtml(windowLabel)} · ${number(metadata.data_points, 0)} 个数据点${sourceLabel ? ` · 来源 ${escapeHtml(sourceLabel)}` : ""}</small>` : ""}
        </div>
        <div class="btc-chart-head-actions">
          <p class="btc-chart-insight">${escapeHtml(hasData ? chartInsight(chartId, riskView) : "数据不足")}</p>
        </div>
      </div>
      ${snapshotStrip || `
      <div class="chart-wrap btc-chart-wrap">
        ${hasData ? `<canvas id="btc-chart-${escapeHtml(chartId)}${escapeHtml(canvasSuffix)}" aria-label="${escapeHtml(title)}" tabindex="0"></canvas>` : `<div class="btc-chart-empty">${escapeHtml(chart.empty_reason || "暂无数据")}</div>`}
      </div>`}
    </article>
  `;
}

// UI3-DEN-002: 快照点降格视图。保持与图表完全同源的数据（labels × datasets），
// 每行一个指标并保留 workbench 检查入口；点数超阈值后 chartCard 自动改回画布。
function renderRiskSnapshotStrip(chartId, chart, riskView, pointCount) {
  const labels = chart.labels || [];
  const datasets = (chart.datasets || [])
    .filter((dataset) => datasetVisibleInRiskView(dataset.label, riskView));
  if (!datasets.length) return "";
  const head = labels.map((label) => `<th>${escapeHtml(String(label))}</th>`).join("");
  const rows = datasets.map((dataset) => {
    const inspection = datasetInspection(chartId, chart, dataset);
    const cells = labels.map((_, index) => {
      const value = dataset.data?.[index];
      const shown = value === null || value === undefined
        ? "—"
        : formatChartValue(value, dataset.value_format || dataset.unit || "raw");
      return `<td>${escapeHtml(String(shown))}</td>`;
    }).join("");
    return `
      <tr ${inspection ? inspectionAttrs(inspection) : ""}>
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
      <p class="btc-risk-snapshot-note">当前快照仅 ${escapeHtml(String(pointCount))} 个数据点，以指标表呈现；积累历史后自动升格为时序图。</p>
    </div>
  `;
}

function fallbackSections() {
  return [
    { id: "summary", title: "总览", charts: ["leverage_pressure_timeline"] },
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
    return inferenceBlock("futures").implication || "当前杠杆层尚未提供明确增量。";
  }
  if (sectionId === "options") {
    const options = inferenceBlock("options").conclusion;
    const levels = inferenceBlock("key_levels").conclusion;
    return [options, levels].filter(Boolean).join("；") || "观察期权情绪、关键价位与保护成本。";
  }
  return "";
}

// 2026-07-23: the previous cross-section chart (one bar per venue
// overlaid with line series for funding/basis) was broken on render:
// mixed-axis confusion between venue names and date strings because
// formatXAxisTick parsed labels as dates. It is now replaced by:
//   1. renderFuturesTable()  — a per-venue HTML table (see further below).
//   2. renderAggregateOiChart() — a standalone 90D single-series line
//      chart sourced from the existing leverage_pressure_timeline payload
//      (the 聚合 OI dataset). The dataset is already in the API response,
//      so no backend changes were needed.
function renderAggregateOiChart(d) {
  const source = d?.futures?.charts?.leverage_pressure_timeline;
  if (!source) return "";
  const labels = Array.isArray(source.labels) ? source.labels : [];
  const oiSeries = (source.datasets || []).find((item) => item.label === "聚合 OI");
  if (!oiSeries || !Array.isArray(oiSeries.data) || !labels.length) return "";
  const metadata = source.metadata || {};
  const windowLabel = metadata.actual_window || "90D";
  const sourceLabel = (metadata.providers || []).join(" / ");
  const canvasId = "btc-chart-aggregate_oi_90d";
  return `
    <article class="card btc-chart-card btc-aggregate-oi-card">
      <header class="btc-card-head">
        <div>
          <p class="eyebrow">AGGREGATE OI · ${escapeHtml(String(windowLabel))}</p>
          <h3>聚合持仓 OI</h3>
        </div>
        <p>来源 ${escapeHtml(sourceLabel || "—")}</p>
      </header>
      <div class="btc-chart-canvas-wrap">
        <canvas id="${canvasId}" role="img" aria-label="聚合持仓 OI 历史图"></canvas>
      </div>
    </article>
  `;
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
          <p class="eyebrow">${escapeHtml(summary.id)}</p>
          <h2>${escapeHtml(summary.title)}</h2>
        </div>
        <p>${escapeHtml(sectionInterpretation(summary.id))}</p>
        <div class="btc-refresh-stack">
          <button class="secondary compact" id="btc-open-summary-evidence" type="button">查看证据与来源</button>
          <button class="primary-button compact" id="btc-refresh" type="button">刷新衍生品快照</button>
        </div>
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
    const auxParts = (section.auxRenderers || []).map((key) => {
      if (key === "crowding_table") return renderFuturesTable();
      if (key === "aggregate_oi_90d") return renderAggregateOiChart(dashboard);
      return "";
    }).join("");
    const chartOrder = section.id === "options"
      ? ["key_levels_history", "strike_surface", "options_risk_premium_history"]
      : (section.charts || []);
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
          <p class="eyebrow">${escapeHtml(section.id)}</p>
          <h2>${escapeHtml(section.title)}</h2>
        </div>
        <p>${escapeHtml(sectionInterpretation(section.id))}</p>
      </div>
      ${auxParts}
      <div class="btc-dashboard-grid">
        ${chartParts}
      </div>
    </section>
  `;
  }).join("");
}

function renderFuturesTable() {
  const rows = dashboard?.futures?.rows || [];
  return `
    <div class="btc-table-wrap">
      <table class="btc-table">
        <thead><tr><th>交易所 / 合约</th><th>标记价</th><th>OI</th><th>OI 变化</th><th>Funding</th><th>Basis</th></tr></thead>
        <tbody>
          ${rows.map((row) => `
            <tr>
              <td><strong>${escapeHtml(row.exchange)}</strong><small>${escapeHtml(row.instrument)}</small></td>
              <td>${money(row.mark_price)}</td>
              <td>${money(row.open_interest_usd)}</td>
              <td>${percent(row.oi_change_pct)}</td>
              <td>${percent(row.funding_rate, 4)}</td>
              <td>${percent(row.basis_pct)}</td>
            </tr>
          `).join("") || '<tr><td colspan="6">期货数据不足</td></tr>'}
        </tbody>
      </table>
    </div>
  `;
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
              <td><strong>${money(row.strike)}</strong></td>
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
    DATA_INSUFFICIENT: "数据不足",
  }[value] || "状态待确认";
}

function maturityBandLabel(value) {
  return { near_term: "近月", medium_term: "中期", far_term: "远月" }[value] || "期限待确认";
}

function wallQualityLabel(value) {
  return {
    high: "高可信",
    medium: "中等可信",
    low: "低可信",
    data_insufficient: "数据不足",
  }[String(value || "").toLowerCase()] || "数据不足";
}

function renderMaturityWall(row, side) {
  const prefix = side === "call" ? "call_wall" : "put_wall";
  const rawPrefix = side === "call" ? "raw_call" : "raw_put";
  const value = row[prefix];
  const candidate = row[`${prefix}_candidate`];
  const raw = row[`${rawPrefix}_max_oi_strike`];
  const strength = row[`${prefix}_strength`];
  const quality = wallQualityLabel(row[`${prefix}_quality`]);
  const reason = row[`${prefix}_reason`] || "尚未形成可审计的有效墙结论。";
  // Prefer trade_meaning from interpretation layer over raw reason
  const interpretation = dashboard?.options?.interpretation;
  const wallEntry = interpretation?.wall_matrix?.find(function(w) {
    return w.expiry === row.expiry && w.side === side.toUpperCase();
  });
  const tradeMeaning = wallEntry?.trade_meaning || "";
  const tradingInstruction = wallEntry?.trading_instruction || "";
  const title = tradeMeaning ? (tradeMeaning + (tradingInstruction ? "\n" + tradingInstruction : "")) : reason;
  if (value !== null && value !== undefined) {
    return `
      <div class="btc-wall-cell is-effective" title="${escapeHtml(title)}">
        <b>${money(value)}</b>
        <small>${escapeHtml(quality)} · 强度 ${number(strength, 0)}/100</small>
        <small>单点 ${percent(row[`${prefix}_concentration`])} · 集群 ${percent(row[`${prefix}_cluster_concentration`])}</small>
      </div>
    `;
  }
  return `
    <div class="btc-wall-cell is-insufficient" title="${escapeHtml(title)}">
      <b>未形成有效墙</b>
      <small>${tradeMeaning ? escapeHtml(tradeMeaning) : (escapeHtml(quality) + (candidate !== null && candidate !== undefined ? ' · 候选 ' + money(candidate) : ''))}</small>
      <small>原始最大 OI：${raw !== null && raw !== undefined ? money(raw) : "—"}</small>
    </div>
  `;
}

function renderWallInterpretation() {
  const interp = dashboard?.options?.interpretation;
  if (!interp) return "";
  const syn = interp.synthesis || {};
  const narr = interp.narrative || {};
  const wallRoles = {
    RESISTANCE: "压力区", SUPPORT: "支撑区", PINNING_MAGNET: "到期钉住",
    BREAKOUT_TRIGGER: "突破触发", PROTECTION_ZONE: "保护区", TARGET_ZONE: "目标区",
    OBSERVATION_CLUSTER: "观察区", NONE: "无"
  };
  const matrix = interp.wall_matrix || [];
  if (!matrix.length) return "";
  return `
    <section class="card btc-interpretation">
      <div class="btc-section-heading">
        <div>
          <p class="eyebrow">WALL INTERPRETATION</p>
          <h2>期权墙解释</h2>
        </div>
        <p>${escapeHtml(narr.headline || syn.summary || "")}</p>
      </div>
      <div class="btc-interp-grid">
        ${matrix.map(function(w) {
          return `
            <div class="btc-interp-card" data-status="${w.status || ''}" data-role="${w.role || ''}">
              <div class="btc-interp-header">
                <span class="btc-interp-horizon">${escapeHtml(w.horizon || '—')}</span>
                <span class="btc-interp-side ${(w.side||'').toLowerCase()}">${w.side === 'CALL' ? 'Call' : 'Put'}</span>
                <span class="btc-interp-role">${wallRoles[w.role] || w.role || '—'}</span>
              </div>
              ${w.strike != null ? '<div class="btc-interp-strike">' + money(w.strike) + '</div>' : '<div class="btc-interp-strike">—</div>'}
              <div class="btc-interp-meaning">${escapeHtml(w.trade_meaning || '')}</div>
              <div class="btc-interp-instruction">${escapeHtml(w.trading_instruction || '')}</div>
              <div class="btc-interp-meta">
                <span>置信 ${escapeHtml(w.confidence || '—')}</span>
                <span>评分 ${w.quality_score != null ? w.quality_score : '—'}</span>
              </div>
            </div>
          `;
        }).join("")}
      </div>
      ${syn.trading_instruction ? '<p class="btc-interp-synopsis">' + escapeHtml(syn.trading_instruction) + '</p>' : ''}
    </section>
  `;
}

function renderMaturityLadder() {
  const rows = dashboard?.options?.maturity_ladder || [];
  const direction = dashboard?.options?.metrics?.options_direction || {};
  const protection = dashboard?.options?.metrics?.protection_cost_regime || {};
  if (!rows.length) return "";
  return `
    <section class="card btc-maturity-ladder">
      <div class="btc-section-heading">
        <div>
          <p class="eyebrow">STANDARD EXPIRIES</p>
          <h2>标准到期日期限矩阵</h2>
        </div>
        <p>${escapeHtml(direction.label || "期权方向数据不足")} · ${escapeHtml(protection.label || "保护成本待评估")}</p>
      </div>
      <p class="btc-maturity-summary">${escapeHtml(direction.primary_reason || "按标准月度与季度到期日比较近远期限，不跨到期日直接累加持仓。")}</p>
      ${(direction.term_conflicts || []).length
        ? `<div class="btc-term-conflicts">${direction.term_conflicts.map((item) => `<span>${escapeHtml(item)}</span>`).join("")}</div>`
        : ""}
      <div class="btc-table-wrap btc-maturity-table-wrap" tabindex="0" aria-label="标准到期日期限矩阵，可横向滚动">
        <table class="btc-table btc-maturity-table">
          <thead><tr>
            <th>期限</th><th>到期日</th><th>DTE</th><th>方向需求</th>
            <th>有效 Put Wall</th><th>Max Pain</th><th>有效 Call Wall</th>
            <th>25D RR</th><th>ATM IV</th><th>Put保护成本</th><th>数据</th>
          </tr></thead>
          <tbody>${rows.map((row) => {
            const skew = row.skew_25d || {};
            const cost = row.protection_cost || {};
            const directionState = skew.status !== "ok"
              ? "DATA_INSUFFICIENT"
              : Number(skew.put_call_skew) >= 0.03
              ? "DOWNSIDE_PROTECTION"
              : Number(skew.put_call_skew) <= -0.03
              ? "UPSIDE_DEMAND"
              : "BALANCED";
            const id = `btc:expiry:${row.expiry}`;
            const maturityFacts = [
              row.put_wall !== null && row.put_wall !== undefined
                ? { id: `${id}:put-wall`, label: "Put Wall", value: money(row.put_wall), relatedIds: ["btc:metric:put-wall"] }
                : null,
              row.max_pain !== null && row.max_pain !== undefined
                ? { id: `${id}:max-pain`, label: "Max Pain", value: money(row.max_pain) }
                : null,
              row.call_wall !== null && row.call_wall !== undefined
                ? { id: `${id}:call-wall`, label: "Call Wall", value: money(row.call_wall), relatedIds: ["btc:metric:call-wall"] }
                : null,
              skew.status === "ok" && skew.put_call_skew !== null && skew.put_call_skew !== undefined
                ? { id: `${id}:skew`, label: "25D RR", value: percent(skew.put_call_skew), relatedIds: ["btc:metric:skew"] }
                : null,
            ].filter(Boolean);
            const expiryContext = [
              row.dte !== null && row.dte !== undefined ? `DTE ${number(row.dte, 0)}` : "",
              row.term_oi_share !== null && row.term_oi_share !== undefined ? `期限 OI ${percent(row.term_oi_share)}` : "",
            ].filter(Boolean).join("；");
            const inspection = {
              id,
              type: "standard-expiry",
              title: `${maturityBandLabel(row.maturity_band)} · ${row.expiry}`,
              current: skew.status === "ok"
                ? { label: "方向需求", value: optionDirectionLabel(directionState), marketTone: directionState === "UPSIDE_DEMAND" ? "bullish" : directionState === "DOWNSIDE_PROTECTION" ? "bearish" : "neutral" }
                : null,
              interpretation: expiryContext,
              evidence: maturityFacts,
              impacts: cost.put_protection_cost_pct === null || cost.put_protection_cost_pct === undefined
                ? []
                : [{ label: "保护成本", summary: `${percent(cost.put_protection_cost_pct)}；${cost.liquidity_status === "usable" ? "流动性可用" : "流动性降级"}。` }],
              sources: btcSourceRows(),
              updatedAt: dashboard?.data_timestamp || dashboard?.generated_at || null,
              relatedIds: ["btc:metric:skew", "btc:metric:put-wall", "btc:metric:call-wall", "btc:metric:protection-cost"],
            };
            return `<tr ${inspectionAttrs(inspection)}>
              <td><b>${escapeHtml(maturityBandLabel(row.maturity_band))}</b><small>${row.cycle === "QUARTERLY" ? "季度" : "月度"}</small></td>
              <td>${escapeHtml(row.expiry)}</td>
              <td>${number(row.dte, 0)}</td>
              <td><span class="btc-term-state" data-state="${escapeHtml(directionState)}">${escapeHtml(optionDirectionLabel(directionState))}</span></td>
              <td>${renderMaturityWall(row, "put")}</td>
              <td class="btc-max-pain">${money(row.max_pain)}</td>
              <td>${renderMaturityWall(row, "call")}</td>
              <td>${skew.status === "ok" ? percent(skew.put_call_skew) : "数据不足"}<small>${escapeHtml(skew.delta_source === "model_estimate" ? "模型Delta" : skew.delta_source === "provider" ? "交易所Delta" : "Delta缺失")}</small></td>
              <td>${percent(row.atm_iv)}</td>
              <td>${percent(cost.put_protection_cost_pct)}<small>${escapeHtml(cost.liquidity_status === "usable" ? "流动性可用" : "流动性降级")}</small></td>
              <td>${escapeHtml(row.data_status === "ok" ? "可用" : "部分可用")}<small>期限 OI ${percent(row.term_oi_share)}</small></td>
            </tr>`;
          }).join("")}</tbody>
        </table>
      </div>
    </section>
  `;
}

function renderMaturityKeyLevelsSnapshot() {
  // 期限结构快照：横轴=到期日，纵轴=价格
  // 每个到期日标注 Call Wall / Put Wall / Max Pain 位置
  // 数据来源：maturity_ladder（当前横截面，不依赖历史归档）
  const rows = dashboard?.options?.maturity_ladder || [];
  if (!rows.length) return "";
  const spot = dashboard?.hedge_context?.spot_price;
  const fmt = (v) => (v === null || v === undefined ? "—" : money(v));
  const items = rows.map((row) => {
    const label = `${row.maturity_band === "near_term" ? "近月" : row.maturity_band === "medium_term" ? "中期" : "远月"} · ${row.expiry}`;
    return `
      <li>
        <span class="mkl-snapshot-label">${escapeHtml(label)}</span>
        <span class="mkl-snapshot-row">
          <m-wall>${fmt(row.put_wall)}</m-wall>
          <m-strike>${fmt(row.max_pain)}</m-strike>
          <m-wall>${fmt(row.call_wall)}</m-wall>
        </span>
      </li>
    `;
  }).join("");
  return `
    <article class="card btc-maturity-snapshot-card">
      <div class="btc-section-heading">
        <div>
          <p class="eyebrow">期限结构快照</p>
          <h2>关键价位 · 各到期日</h2>
        </div>
        <p>现价 ${spot ? money(spot) : "—"} · 每个到期日的 Call Wall / Max Pain / Put Wall</p>
      </div>
      <ul class="mkl-snapshot-list">${items}</ul>
    </article>
  `;
}

function renderHedgePlanner() {
  const context = dashboard?.hedge_context || {};
  return `
    <section class="btc-bottom-group btc-protection-group${isHedgePlannerCollapsed ? " is-collapsed" : ""}">
      <div class="btc-section-heading">
        <div><p class="eyebrow">LIMITED RISK PROTECTION</p><h2>网格与现货保护规划</h2></div>
        <p>根据当前 IV、关键价位与保护成本，比较有限风险保护和降低敞口。</p>
        ${renderDisclosureToggle({
          controls: "btc-protection-body",
          expanded: !isHedgePlannerCollapsed,
          expandLabel: "展开规划",
          collapseLabel: "收起规划",
          className: "btc-protection-toggle",
        })}
      </div>
      <div id="btc-protection-body" class="btc-bottom-group-body btc-hedge-layout" ${isHedgePlannerCollapsed ? "hidden" : ""}>
        <form class="card btc-hedge-form" id="btc-hedge-form">
          <fieldset class="btc-hedge-section">
            <legend>标的</legend>
            <label><span>组合类型</span>
              <button class="dropdown"
                      data-dropdown-id="btc-hedge-portfolio-type"
                      data-dropdown-size="default"
                      data-btc-hedge-field="portfolio_type"
                      type="button"
                      aria-haspopup="listbox"
                      aria-expanded="false">
                <span class="dropdown-icon" data-slot="icon" hidden></span>
                <span class="dropdown-label">空网格</span>
                <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
              </button>
              <input type="hidden" name="portfolio_type" value="short_grid" data-btc-hedge-hidden="portfolio_type" />
            </label>
            <label><span>现价 USD</span><input name="spot_price" type="number" min="1" step="any" value="${escapeHtml(String(context.spot_price || 61200))}" required></label>
          </fieldset>
          <fieldset class="btc-hedge-section" data-hedge-grid-fieldset>
            <legend>网格区间</legend>
            <label><span>网格下沿</span><input name="grid_lower" type="number" min="1" value="45000"></label>
            <label><span>网格上沿</span><input name="grid_upper" type="number" min="1" value="62000"></label>
          </fieldset>
          <fieldset class="btc-hedge-section">
            <legend>风控参数</legend>
            <label><span>净名义金额 USD</span><input name="net_notional_usd" type="number" min="0" value="5000"></label>
            <label><span>保护预算 USD</span><input name="hedge_budget_usd" type="number" min="0" value="150"></label>
            <label><span>到期期限</span>
              <button class="dropdown"
                      data-dropdown-id="btc-hedge-preferred-expiry"
                      data-dropdown-size="default"
                      data-btc-hedge-field="preferred_expiry_bucket"
                      type="button"
                      aria-haspopup="listbox"
                      aria-expanded="false">
                <span class="dropdown-icon" data-slot="icon" hidden></span>
                <span class="dropdown-label">60D</span>
                <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
              </button>
              <input type="hidden" name="preferred_expiry_bucket" value="60D" data-btc-hedge-hidden="preferred_expiry_bucket" />
            </label>
            <label><span>有限风险价差</span>
              <button class="dropdown"
                      data-dropdown-id="btc-hedge-allow-debit-spread"
                      data-dropdown-size="default"
                      data-btc-hedge-field="allow_debit_spread"
                      type="button"
                      aria-haspopup="listbox"
                      aria-expanded="false">
                <span class="dropdown-icon" data-slot="icon" hidden></span>
                <span class="dropdown-label">允许</span>
                <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
              </button>
              <input type="hidden" name="allow_debit_spread" value="true" data-btc-hedge-hidden="allow_debit_spread" />
            </label>
          </fieldset>
          <div class="btc-hedge-actions">
            <button class="button" type="submit">
              <span>生成保护方案</span>
              <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M3 8 H12 M9 5 L12 8 L9 11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
            </button>
            <p class="btc-hedge-hint" data-hedge-hint>系统会比较买入保护、借记价差与降低敞口，只输出有限风险动作，不执行下单。</p>
          </div>
        </form>
        ${renderHedgePlan()}
      </div>
    </section>
  `;
}

function setHedgePlannerCollapsed(collapsed) {
  isHedgePlannerCollapsed = Boolean(collapsed);
  const group = document.querySelector(".btc-protection-group");
  const button = group?.querySelector(".btc-protection-toggle");
  const body = group?.querySelector("#btc-protection-body");

  group?.classList.toggle("is-collapsed", isHedgePlannerCollapsed);
  setDisclosureState(button, !isHedgePlannerCollapsed);
  if (body) body.hidden = isHedgePlannerCollapsed;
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
      <p><strong>影响</strong>${escapeHtml(block.implication || "等待更多有效数据。")}</p>
    </article>
  `).join("");
  return `
    <section class="btc-bottom-group btc-audit-group${isAuditGroupCollapsed ? " is-collapsed" : ""}">
      <div class="btc-section-heading">
        <div><p class="eyebrow">EVIDENCE & AUDIT</p><h2>指标状态 · 多空证据</h2></div>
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

function renderHedgePlan() {
  if (!hedgePlan) {
    return `
      <article class="card btc-hedge-result btc-hedge-result--empty">
        <p class="eyebrow">方案</p>
        <h3>填写现货或网格敞口</h3>
        <p>提交表单后系统会比较买入保护、借记价差与降低网格敞口，只输出有限风险动作，不执行下单。</p>
      </article>
    `;
  }
  return `
    <article class="card btc-hedge-result">
      <p class="eyebrow">方案</p>
      <h3>${escapeHtml(hedgePlan.label)}</h3>
      <p>${escapeHtml(hedgePlan.explanation)}</p>
      <div class="btc-plan-metrics">
        <span>建议动作 <b>${escapeHtml(hedgePlan.label)}</b></span>
        <span>保护区 <b>${escapeHtml(hedgePlan.protection_zone || "—")}</b></span>
        <span>预计成本 <b>${money(hedgePlan.estimated_premium_usd)}</b></span>
        <span>预算 <b>${hedgePlan.budget_ok === null ? "未判断" : hedgePlan.budget_ok ? "范围内" : "超预算"}</b></span>
      </div>
      ${(hedgePlan.warnings || []).map((item) => `<p class="btc-warning">${escapeHtml(item)}</p>`).join("")}
    </article>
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
    detail: entry?.detail || "—",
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
  const snapshotAt = dashboard?.data_timestamp || dashboard?.generated_at;
  const snapReady = snapshotState === "live" || snapshotState === "healthy" || snapshotState === "ok";
  const snapshotItem = governanceProviderItem("快照时间", {
    value: snapshotAt ? formatDateTime(snapshotAt) : "等待快照",
    // UI3-COPY-002: 新旧程度统一走 core/freshness.js 的 TTL→措辞映射。
    detail: snapshotAt ? snapshotFreshnessDetail(snapshotAt) : "尚未生成有效快照",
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
  inspectionRegistry.clear();
  // Register every chart identity before selection reconciliation, not lazily
  // on hover: refresh and URL recovery must resolve the current dataset too.
  for (const [chartId, chart] of Object.entries(allCharts())) {
    for (const dataset of chart?.datasets || []) {
      const mapping = DATASET_INSPECTION_MAP[dataset.label];
      if (mapping && !inspectionRegistry.has(`btc:metric:${mapping.key}`)) datasetInspection(chartId, chart, dataset);
    }
  }
  return `
    <div class="btc-derivatives-page">
      <div class="workbench-page-layout btc-workbench-layout">
        <div class="workbench-primary btc-workbench-primary">
          <div class="btc-layout-row btc-layout-row--overview btc-workbench-overview">
            <div class="btc-workbench-chart">${renderSummarySection()}</div>
          </div>
          ${renderChartToolbar()}
          ${renderMaturityLadder()}
          ${renderWallInterpretation()}
          <div class="btc-layout-row btc-layout-row--charts">
            ${renderChartSections()}
          </div>
          <div class="btc-layout-row btc-layout-row--protection">
            <div class="btc-layout-main">${renderHedgePlanner()}</div>
          </div>
          ${renderAuditGroup()}
          ${renderGovernanceGroup()}
        </div>
        <aside class="workbench-inspector" id="btc-workbench-inspector" hidden></aside>
      </div>
    </div>
  `;
}

function firstChartInspection(chartId) {
  const chart = allCharts()[chartId];
  const dataset = (chart?.datasets || []).find((item) => DATASET_INSPECTION_MAP[item.label]);
  return dataset ? datasetInspection(chartId, chart, dataset) : null;
}

function mountBtcWorkbench(root) {
  if (!root) return;
  if (!workbenchState) workbenchState = createWorkbenchState({ scopeId: "btc-derivatives" });
  inspector?.destroy();
  chartResizeObserver?.disconnect();
  interactionController?.abort();
  workbenchUnsubscribe?.();
  interactionController = new AbortController();
  const { signal } = interactionController;
  inspector = mountInspector(root.querySelector("#btc-workbench-inspector"), {
    state: workbenchState,
    returnFocus: () => root.querySelector("#btc-refresh"),
  });
  chartResizeObserver = observeChartsForPage(
    root.querySelector(".btc-workbench-primary"),
    "btc-derivatives-",
    { signal },
  );
  const selectable = (target) => target instanceof Element ? target.closest("[data-workbench-selectable]") : null;
  const commit = (element) => {
    const item = element && inspectionRegistry.get(element.dataset.workbenchId);
    if (item) workbenchState.select(item, { trigger: element });
  };
  root.addEventListener("pointerover", (event) => {
    const element = selectable(event.target);
    const item = element && inspectionRegistry.get(element.dataset.workbenchId);
    if (item) workbenchState.preview(item);
  }, { signal });
  root.addEventListener("pointerout", (event) => {
    const element = selectable(event.target);
    if (element && !element.contains(event.relatedTarget)) workbenchState.clearPreview();
  }, { signal });
  root.addEventListener("focusin", (event) => {
    const element = selectable(event.target);
    const item = element && inspectionRegistry.get(element.dataset.workbenchId);
    if (item) workbenchState.preview(item);
  }, { signal });
  root.addEventListener("focusout", (event) => {
    const element = selectable(event.target);
    if (element && !element.contains(event.relatedTarget)) workbenchState.clearPreview();
  }, { signal });
  root.addEventListener("click", (event) => commit(selectable(event.target)), { signal });
  root.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const element = selectable(event.target);
    if (element) {
      event.preventDefault();
      commit(element);
      return;
    }
    if (event.target instanceof HTMLCanvasElement) {
      const chartId = event.target.closest("[data-chart-id]")?.dataset.chartId;
      const item = firstChartInspection(chartId);
      if (item) {
        event.preventDefault();
        workbenchState.select(item, { trigger: event.target });
      }
    }
  }, { signal });
  workbenchUnsubscribe = workbenchState.subscribe((snapshot) => {
    markWorkbenchRelations(root, snapshot);
  });
  inspectionRegistry.forEach((item, id) => {
    const next = { value: item.current?.value, state: item.current?.marketTone };
    const previous = previousWorkbenchValues.get(id);
    const element = root.querySelector(`[data-workbench-id="${CSS.escape(id)}"]`);
    if (previous && element) {
      animateValueChange(element, previous.value, next.value, { signal });
      animateStateChange(element, previous.state, next.state, { signal });
    }
    previousWorkbenchValues.set(id, next);
  });
  const selectedId = workbenchState.getSnapshot().selection?.id;
  if (selectedId) {
    const nextSelection = inspectionRegistry.get(selectedId);
    const nextTrigger = root.querySelector(`[data-workbench-id="${CSS.escape(selectedId)}"]`);
    if (nextSelection) workbenchState.select(nextSelection, { trigger: nextTrigger });
    else {
      workbenchState.clearSelection({ restoreFocus: false });
      (root.querySelector("#btc-refresh") || root).focus?.({ preventScroll: true });
    }
  }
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

// 2026-07-23: single-series line chart for the 聚合 OI 90D view.
// Sourced from dashboard.futures.charts.leverage_pressure_timeline, but
// rendered separately because allCharts() does not include this derived
// chart (it would conflict with the 3-dataset time-series chart on the
// summary section).
function renderAggregateOiSingleChart() {
  const source = dashboard?.futures?.charts?.leverage_pressure_timeline;
  if (!source) return;
  const labels = Array.isArray(source.labels) ? source.labels : [];
  const oiSeries = (source.datasets || []).find((item) => item.label === "聚合 OI");
  if (!oiSeries || !Array.isArray(oiSeries.data) || !labels.length) return;
  const canvas = document.getElementById("btc-chart-aggregate_oi_90d");
  if (!canvas) return;
  const color = getSeriesColor("聚合 OI");
  const dataset = lineDataset(
    "聚合 OI",
    oiSeries.data,
    color,
    {
      yAxisID: "y_oi",
      valueFormat: oiSeries.value_format || "compact_usd",
      unit: oiSeries.unit || "USD",
      fill: true,
      tension: 0.18,
    },
  );
  renderChart(
    "btc-derivatives-aggregate_oi_90d",
    canvas,
    {
      type: "line",
      axes: {
        y_oi: {
          profile: "volume",
          position: "left",
          unit: "USD",
          padding_ratio: 0.08,
        },
      },
      annotations: [],
      data: { labels, datasets: [dataset] },
      options: {},
    },
  );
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

function chartInspectionFromElements(chartId, chartPayload, elements, chartInstance) {
  const first = elements?.[0];
  if (!first || !chartInstance) return null;
  const renderedDataset = chartInstance.data?.datasets?.[first.datasetIndex];
  return datasetInspection(chartId, chartPayload, renderedDataset);
}

function renderSingleChart(chartId, riskView = null) {
  const chart = allCharts()[chartId];
  if (!chart || chart.status !== "ok" || Number(chart.metadata?.data_points || 0) <= 0) return;
  const canvas = document.getElementById(`btc-chart-${chartId}${riskView ? `-${riskView}` : ""}`);
  if (!canvas) return;
  const expanded = expandFundingZeroCrossings(chart.labels || [], chart.datasets || []);
  const datasets = expanded.datasets
    .filter((dataset) => datasetVisibleInRiskView(dataset.label, riskView))
    .flatMap((dataset, index) => {
    const color = getSeriesColor(
      dataset.label,
      FALLBACK_PALETTE_LABELS[index % FALLBACK_PALETTE_LABELS.length],
    );
    const extra = {
      yAxisID: dataset.y_axis_id || "y",
      valueFormat: dataset.value_format,
      unit: dataset.unit,
      ...(dataset.style || {}),
    };
    if (dataset.chart_type !== "bar" && finiteSeriesPointCount(dataset.data) === 1) {
      extra.pointRadius = Math.max(Number(extra.pointRadius) || 0, 4);
      extra.pointHoverRadius = Math.max(Number(extra.pointHoverRadius) || 0, 6);
      extra.pointHitRadius = Math.max(Number(extra.pointHitRadius) || 0, 18);
    }
    const rendered = dataset.chart_type === "bar"
      ? barDataset(dataset.label, dataset.data, color, extra)
      : lineDataset(dataset.label, dataset.data, color, extra);
    if (dataset.label !== "Funding Z") return [rendered];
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
  renderChart(`btc-derivatives-${chartId}${riskView ? `-${riskView}` : ""}`, canvas, {
    type: chart.type === "mixed" ? "line" : chart.type,
    axes: axesForRiskView(chart.axes, riskView),
    annotations,
    data: { labels: expanded.labels, datasets },
    expiryAnchors: chartId === "key_levels_history" ? buildMaturityExpiryAnchors(expanded.labels) : [],
    options: {
      onHover(_event, elements, chartInstance) {
        const item = chartInspectionFromElements(chartId, chart, elements, chartInstance);
        if (item) workbenchState?.preview(item);
        else workbenchState?.clearPreview();
      },
      onClick(_event, elements, chartInstance) {
        const item = chartInspectionFromElements(chartId, chart, elements, chartInstance);
        if (item) workbenchState?.select(item, { trigger: canvas });
      },
      scales: expanded.labels.length === 1
        ? { x: { offset: true } }
        : {},
      plugins: {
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
}

function renderCharts() {
  // PERF-R3: 每个图表实例的构建入队（每帧最多一个），避免多图同步创建
  // 形成 1.6s 级长任务。页面重渲染前 destroyChartsForPage 会清空队列。
  const tasks = [];
  Object.keys(allCharts()).forEach((chartId) => {
    if (chartId === "options_risk_premium_history") {
      Object.keys(RISK_CHART_VIEWS).forEach((view) => tasks.push(() => renderSingleChart(chartId, view)));
      return;
    }
    tasks.push(() => renderSingleChart(chartId));
  });
  // 2026-07-23: the new aggregate_oi_90d chart is derived from
  // leverage_pressure_timeline (single dataset) and not in allCharts();
  // render it explicitly so it picks up the canvas we emitted in
  // renderAggregateOiChart().
  if (document.getElementById("btc-chart-aggregate_oi_90d")) {
    tasks.push(() => renderAggregateOiSingleChart());
  }
  tasks.forEach((task) => scheduleChartBuild(task));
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
      ${renderHero({ banner })}
      <section class="card btc-warming-panel" role="status" aria-live="polite" aria-label="衍生品快照正在准备中">
        <p class="eyebrow">WARMING</p>
        <h2>正在重建衍生品快照</h2>
        <p class="btc-warming-note">首次构建通常需要数秒；完成后自动展示，不需要手动刷新。</p>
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

function updateFiltersFromControls(form) {
  workbenchUrl?.clearContext();
  const values = new FormData(form);
  filters = {
    window: String(values.get("window") || ""),
    expiryMode: String(values.get("expiry_mode") || "fixed"),
    maturityBucket: String(values.get("maturity_bucket") || "60D"),
    selectedExpiry: String(values.get("expiry_mode") || "fixed") === "fixed"
      ? String(values.get("selected_expiry") || "")
      : "",
    strikeRangePct: String(values.get("strike_range_pct") || "30"),
  };
}

function updateHedgeFormForPortfolioType(portfolioType) {
  const gridFieldset = document.querySelector("[data-hedge-grid-fieldset]");
  const hintEl = document.querySelector("[data-hedge-hint]");
  const isSpot = portfolioType === "spot_only";
  const isNeutral = portfolioType === "neutral_grid";
  const hideGrid = isSpot || isNeutral;
  if (gridFieldset) {
    gridFieldset.style.display = hideGrid ? "none" : "";
  }
  if (hintEl) {
    if (isSpot) {
      hintEl.textContent = "系统会比较买入 Put 保护与降低现货敞口，只输出有限风险动作，不执行下单。";
    } else if (isNeutral) {
      hintEl.textContent = "中性网格暂不增加方向保护，继续监控衍生品证据与网格距离。";
    } else {
      hintEl.textContent = "系统会比较买入保护、借记价差与降低网格敞口，只输出有限风险动作，不执行下单。";
    }
  }
}

function bindEvents() {
  document.getElementById("btc-open-summary-evidence")?.addEventListener("click", (event) => {
    const item = firstChartInspection("leverage_pressure_timeline");
    if (item) workbenchState?.select(item, { trigger: event.currentTarget });
  });
  document.getElementById("btc-refresh")?.addEventListener("click", () => {
    loadDashboard({ refresh: true }).catch(handleLoadError);
  });
  document.getElementById("btc-chart-controls")?.addEventListener("change", (event) => {
    updateFiltersFromControls(event.currentTarget);
    // 筛选变更：目标快照与内存快照不同，禁用 SWR 立即重绘（同上）。
    loadDashboard({ swr: false }).catch(handleLoadError);
  });
  mountBtcChartDropdowns();
  document.querySelector(".btc-protection-toggle")?.addEventListener("click", () => {
    setHedgePlannerCollapsed(!isHedgePlannerCollapsed);
  });
  document.querySelector(".btc-audit-toggle")?.addEventListener("click", () => {
    setAuditGroupCollapsed(!isAuditGroupCollapsed);
  });
  document.getElementById("btc-hedge-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const valueOrNull = (name) => {
      const value = Number(form.get(name));
      return Number.isFinite(value) && value > 0 ? value : null;
    };
    const payload = {
      portfolio_type: form.get("portfolio_type"),
      underlying: "BTC",
      spot_price: valueOrNull("spot_price"),
      grid_lower: valueOrNull("grid_lower"),
      grid_upper: valueOrNull("grid_upper"),
      net_notional_usd: Number(form.get("net_notional_usd") || 0),
      hedge_budget_usd: Number(form.get("hedge_budget_usd") || 0),
      preferred_expiry_bucket: form.get("preferred_expiry_bucket"),
      allow_debit_spread: form.get("allow_debit_spread") === "true",
      iv_state: dashboard?.hedge_context?.iv_state,
      liquidity_state: dashboard?.hedge_context?.liquidity_state,
    };
    const epoch = pageEpoch;
    try {
      const nextPlan = await api.planBtcDerivativeHedge(payload);
      if (!pageMounted || epoch !== pageEpoch) return;
      hedgePlan = nextPlan;
      setRoot(renderPageShell(statusBanner("有限风险保护方案已更新", "neutral")), { pageTransition: true });
      mountBtcWorkbench(document.getElementById("page-root"));
      bindEvents();
      renderCharts();
      // Re-initialize hedge form visibility
      const hf = document.getElementById("btc-hedge-form");
      if (hf) {
        const pts = hf.querySelector("input[name=\"portfolio_type\"]");
        if (pts) updateHedgeFormForPortfolioType(pts.value);
      }
    } catch (error) {
      if (pageMounted && epoch === pageEpoch) showError(error);
    }
  });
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
  const existing = document.querySelector(".btc-workbench-layout");
  if (dashboard && existing) {
    let notice = existing.querySelector(".btc-operation-status");
    if (!notice) {
      notice = document.createElement("p");
      notice.className = "btc-operation-status workbench-recovery-note";
      notice.setAttribute("role", "status");
      existing.querySelector(".btc-workbench-primary")?.prepend(notice);
    }
    notice.textContent = "更新未完成，已保留上一份可用衍生品快照。";
    workbenchUrl?.dataReady();
    return;
  }
  setRoot(renderPageShell(statusBanner("衍生品数据读取失败，请稍后重试", "error")), { pageTransition: true });
  mountBtcWorkbench(document.getElementById("page-root"));
  bindEvents();
  renderCharts();
  workbenchUrl?.dataReady();
}

// 2026-10-11（加载归因批）：把"快照 → 整页 DOM + 图表"的渲染尾部抽成独立
// 函数，供两条路径复用：SWR 切页立即重绘（后台再拉新数据），以及数据落地
// 后的正式渲染。原实现里这段只在 fetch 之后执行，切页时先空白等待。
async function renderCurrentDashboard({ banner = "", freshness = "" } = {}) {
  syncFiltersFromDashboard();
  destroyChartsForPage("btc-derivatives-");
  setRoot(renderPageShell(banner, freshness), { pageTransition: true });
  const pageRoot = document.getElementById("page-root");
  mountBtcWorkbench(pageRoot);
  await hydrateKnowledgeTooltips(pageRoot);
  // 卸载竞态：hydrate 期间页面可能已被切走，DOM 已不在文档中。
  if (!pageRoot.isConnected) return;
  bindEvents();
  renderCharts();
  workbenchUrl?.dataReady();
  // Initialize hedge form visibility based on current portfolio_type
  const hedgeForm = document.getElementById("btc-hedge-form");
  if (hedgeForm) {
    const ptHidden = hedgeForm.querySelector("input[name=\"portfolio_type\"]");
    if (ptHidden) updateHedgeFormForPortfolioType(ptHidden.value);
  }
  mountBtcHedgeDropdowns();
  revealInitialDashboard();
}

async function loadDashboard({ refresh = false, swr = true } = {}) {
  requestController?.abort();
  const controller = new AbortController();
  requestController = controller;
  const ensureCurrent = () => {
    if (controller.signal.aborted || requestController !== controller) throw new DOMException("Page request superseded", "AbortError");
  };
  if (!dashboard) {
    setRoot(renderWarmingShell(statusBanner("正在读取衍生品快照", "loading")));
  }
  // SWR：切页回来时内存里已有快照 → 先立即重绘旧内容（无空白等待、
  // 无整页图表重建的感知卡顿），随后仍在下面拉取最新快照；只有快照
  // 真的变化时才做第二次 teardown/重建。筛选项变更（swr=false）跳过。
  const staleWhileRevalidate = Boolean(dashboard) && !refresh && swr;
  if (staleWhileRevalidate) {
    await renderCurrentDashboard({});
    ensureCurrent();
  }
  let nextDashboard = dashboard;
  if (refresh) {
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
      { signal: controller.signal },
    );
    ensureCurrent();
    // Auto-fetch when initial read returns data_insufficient (matches analysis.js
    // pattern for the technical indicator page). Only attempt once per page load
    // to avoid loops; subsequent user clicks on the refresh button still work.
    if (nextDashboard?.snapshot_state === "data_insufficient" && !autoRefreshAttempted) {
      autoRefreshAttempted = true;
      setRoot(renderWarmingShell(statusBanner("首次加载自动拉取衍生品实时数据", "info")), { pageTransition: true });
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
  // SWR 命中：拉回的快照与内存快照同一份（generated_at 相同）→ 刚才的
  // 立即重绘已对齐当前数据，跳过第二次整页 teardown/重建。
  const unchanged = staleWhileRevalidate
    && nextDashboard
    && dashboard
    && nextDashboard.generated_at
    && nextDashboard.generated_at === dashboard.generated_at;
  if (unchanged) {
    dashboard = nextDashboard;
    workbenchUrl?.dataReady();
    return;
  }
  dashboard = nextDashboard;
  await renderCurrentDashboard({ freshness: refresh ? "衍生品快照已刷新" : "" });
}

export async function renderBtcDerivatives({ commands } = {}) {
  if (!workbenchState) workbenchState = createWorkbenchState({ scopeId: "btc-derivatives" });
  workbenchUrl = mountWorkbenchUrlState(workbenchState, inspectionRegistry, { fallbackId: "btc-refresh" });
  pageEpoch += 1;
  pageMounted = true;
  commands?.register({ id: "btc:refresh", label: "刷新当前 BTC 衍生品", run: () => loadDashboard({ refresh: true }) });
  commands?.register({ id: "btc:focus-window", label: "聚焦 BTC 时间窗口", enabled: () => Boolean(document.querySelector('[data-dropdown-id="btc-window"]')), run: () => document.querySelector('[data-dropdown-id="btc-window"]')?.focus() });
  commands?.register({ id: "btc:focus-maturity", label: "聚焦标准到期日期限矩阵", enabled: () => Boolean(document.querySelector(".btc-maturity-table-wrap")), run: () => document.querySelector(".btc-maturity-table-wrap")?.focus() });
  commands?.register({ id: "btc:close-inspector", label: "关闭当前 Inspector", enabled: () => Boolean(workbenchState?.getSnapshot().selection), run: () => workbenchState.clearSelection() });
  autoRefreshAttempted = false;
  initialDashboardRevealPlayed = false;
  isHedgePlannerCollapsed = true;
  isAuditGroupCollapsed = true;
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
      pageMounted = false;
      pageEpoch += 1;
      clearAutoRefresh();
      if (pageGuideFab) {
        pageGuideFab.unmount();
        pageGuideFab = null;
      }
      requestController?.abort();
      interactionController?.abort();
      interactionController = null;
      workbenchUnsubscribe?.();
      workbenchUnsubscribe = null;
      chartResizeObserver?.disconnect();
      chartResizeObserver = null;
      inspector?.destroy();
      inspector = null;
      workbenchUrl?.destroy();
      workbenchUrl = null;
      workbenchState?.destroy();
      workbenchState = null;
      inspectionRegistry.clear();
      previousWorkbenchValues.clear();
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

function scheduleAutoRefresh() {
  if (autoRefreshTimer || !pageMounted) return;
  const epoch = pageEpoch;
  autoRefreshTimer = setTimeout(async () => {
    autoRefreshTimer = null;
    if (typeof document !== "undefined" && document.hidden) {
      scheduleAutoRefresh();
      return;
    }
    try {
      await loadDashboard();
    } catch (error) {
      if (error?.name !== "AbortError") {
        console.warn("btc-derivatives:auto-refresh", error);
      }
    } finally {
      if (pageMounted && epoch === pageEpoch) scheduleAutoRefresh();
    }
  }, AUTO_REFRESH_MS);
}
