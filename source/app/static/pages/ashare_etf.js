import { mountAutomaticRead } from "../ui/automaticRead.js";
import { api, invalidateCache } from "../core/api.js";
import { waitForAbortableDelay } from "../core/precompute.js";
import {
  escapeHtml,
  formatDateTime,
  formatNumber,
  revealStagger,
  setRoot,
  statusBanner,
} from "../core/dom.js";
import { destroyChartsForPage, lineDataset, renderChart } from "../ui/charts.js";
import { mountDropdown } from "../ui/dropdown.js";
import { renderGovernanceLedger, defaultToneForState } from "../ui/governanceLedger.js";
import { FRESHNESS_STATUS_TEXT, formatAge, formatSnapshotTime, snapshotFreshnessDetail } from "../core/freshness.js";

// §Monet palette lock — read from CSS so the equity-curve chart and the
// 0-axis baseline stay aligned with the rest of the site even if the
// theme is later retuned in styles.css :root.
function _monetToken(name, fallback) {
  if (typeof window === "undefined" || !window.getComputedStyle) return fallback;
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

const STORAGE_KEY = "ashare.etf.dca.rebalance.v1";

const HALO_ETFS = [
  { symbol: "563010.SH", code: "563010", name: "电信ETF", bucket: "HALO", role: "防御红利 / 数字基础设施" },
  { symbol: "512660.SH", code: "512660", name: "军工ETF", bucket: "HALO", role: "事件驱动 / 高弹性进攻" },
  { symbol: "516950.SH", code: "516950", name: "基建ETF", bucket: "HALO", role: "稳增长 / 政策驱动" },
  { symbol: "512400.SH", code: "512400", name: "有色金属ETF", bucket: "HALO", role: "资源周期 / 高波动进攻" },
  { symbol: "159930.SZ", code: "159930", name: "能源ETF", bucket: "HALO", role: "资源周期 / 红利周期" },
  { symbol: "561560.SH", code: "561560", name: "电力ETF", bucket: "HALO", role: "公用事业 / 稳定现金流" },
];

const CASHFLOW_ETF = {
  symbol: "159201.SZ",
  code: "159201",
  name: "现金流ETF",
  bucket: "CASHFLOW",
  role: "防御底仓 / 现金流因子",
};

const QUOTE_ETFS = [...HALO_ETFS, CASHFLOW_ETF];

const HALO_SYMBOLS = new Set(HALO_ETFS.map((item) => item.symbol));
const CASHFLOW_SYMBOL = CASHFLOW_ETF.symbol;

let activeController = null;
let planController = null;
let latestPayload = null;
let quotesReadPending = false;
let latestPlan = null;
let debounceTimer = null;
let quoteRetryTimer = null;
let quoteRefreshAttempts = 0;
let equityReadPending = false;
let equityRefreshQueued = false;
let equityHistoryTrackingSignal = null;
let initialContentRevealPlayed = false;
let initialEquityRevealPlayed = false;
let etfView = "overview";
let state = readSavedState();

function defaultState() {
  return {
    mode: "weekly_dca_quarterly_rebalance",
    cashToInvest: "5000",
    holdingsCash: "",
    rebalanceOffsetDays: 0,
    positions: Object.fromEntries(
      QUOTE_ETFS.map((item) => [item.symbol, { shares: 0, costPrice: "0", currentPrice: "" }]),
    ),
  };
}

function readSavedState() {
  try {
    const parsed = JSON.parse(window.localStorage?.getItem(STORAGE_KEY) || "null");
    const base = defaultState();
    if (!parsed || typeof parsed !== "object") return base;
    const savedPositions =
      parsed.positions && typeof parsed.positions === "object" ? parsed.positions : {};
    const filteredPositions = Object.fromEntries(
      Object.entries(savedPositions).filter(([symbol]) => HALO_SYMBOLS.has(symbol) || symbol === CASHFLOW_SYMBOL),
    );
    return {
      ...base,
      mode: parsed.mode === "monthly_dca_quarterly_rebalance" ? "monthly_dca_quarterly_rebalance" : "weekly_dca_quarterly_rebalance",
      cashToInvest: parsed.cashToInvest != null && Number.isFinite(Number(parsed.cashToInvest))
        ? String(parsed.cashToInvest) : base.cashToInvest,
      holdingsCash: parsed.holdingsCash != null && Number.isFinite(Number(parsed.holdingsCash))
        ? String(parsed.holdingsCash) : "",
      rebalanceOffsetDays: Math.max(0, Math.min(5, Math.round(Number(parsed.rebalanceOffsetDays) || 0))),
      positions: {
        ...base.positions,
        ...filteredPositions,
      },
    };
  } catch {
    return defaultState();
  }
}

function saveState() {
  try {
    window.localStorage?.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // Local storage can be disabled; the planner remains usable for this session.
  }
}

function allQuotes(payload = latestPayload) {
  return (payload?.groups || []).flatMap((group) => group.items || []);
}

function quoteBySymbol(payload = latestPayload) {
  const output = new Map();
  allQuotes(payload).forEach((item) => {
    const suffix = item.market === "SH" ? ".SH" : ".SZ";
    output.set(`${item.code}${suffix}`, item);
  });
  return output;
}

function currentPriceFor(item) {
  const quote = quoteBySymbol().get(item.symbol);
  return Number(quote?.last_price || quote?.prev_close || 0);
}

function priceSourceLabel(item) {
  const quote = quoteForDefinition(item);
  if (quote?.last_price != null) return "最新价";
  if (quote?.prev_close != null) return "昨收价";
  return "等待行情";
}

function money(value, digits = 2) {
  if (value === null || value === undefined || value === "") return "-";
  const number = Number(value);
  if (!Number.isFinite(number)) return "-";
  // ETF quotes trade in thousandths; the shared formatter caps at 2 decimals.
  if (digits === 3) return number.toLocaleString("en-US", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
  return formatNumber(number, digits);
}

function pct(value) {
  if (value === null || value === undefined || value === "") return "-";
  const number = Number(value);
  if (!Number.isFinite(number)) return "-";
  return `${formatNumber(number * 100, 2)}%`;
}

function amountText(value) {
  if (value === null || value === undefined || value === "") return "-";
  const number = Number(value);
  if (!Number.isFinite(number)) return "-";
  if (Math.abs(number) >= 100000000) return `${formatNumber(number / 100000000, 2)} 亿`;
  if (Math.abs(number) >= 10000) return `${formatNumber(number / 10000, 2)} 万`;
  return formatNumber(number, 2);
}

function sideLabel(side) {
  return { BUY: "买入", SELL: "卖出", HOLD: "不操作" }[side] || "不操作";
}

function sideClass(side) {
  return { BUY: "chip-bullish", SELL: "chip-bearish", HOLD: "chip-neutral" }[side] || "chip-neutral";
}

const ETF_STATE_TEXT_CLASS = {
  ON_TARGET: "etf-state-color--on-target",
  UNDERWEIGHT: "etf-state-color--underweight",
  OVERWEIGHT: "etf-state-color--overweight",
  BUY_PLANNED: "etf-state-color--buy",
  SELL_PLANNED: "etf-state-color--sell",
  NO_ADD: "etf-state-color--neutral",
  LOT_BLOCKED: "etf-state-color--blocked",
  CASH_LEFT: "etf-state-color--blocked",
  DATA_STALE: "etf-state-color--warning",
  INPUT_MISSING: "etf-state-color--blocked",
};

function etfStateTextClass(state) {
  return ETF_STATE_TEXT_CLASS[state] || "";
}

function modeLabel(mode = state.mode) {
  return mode === "monthly_dca_quarterly_rebalance" ? "月度定投+季度调仓" : "周度定投+季度调仓";
}

function cashflowFrequencyLabel() {
  return state.mode === "monthly_dca_quarterly_rebalance" ? "月定投" : "周定投";
}

function sourceStatusLabel(payload) {
  if (!payload) return "读取中";
  if (payload.source_status === "ok" && payload.cache_status === "live") return "实时行情";
  // UI3-COPY-002: 缓存档措辞统一走 core/freshness.js。
  if (payload.cache_status === "stale") return FRESHNESS_STATUS_TEXT.cached;
  if (payload.source_status === "partial") return "部分可用";
  if (payload.source_status === "error") return "行情暂不可用";
  return "行情可用";
}

function renderShell() {
  setRoot(`
    <section id="etf-equity-curve"></section>
    <section class="card etf-market-panel" aria-label="ETF 标的与执行">
      <header class="etf-view-toolbar" aria-label="ETF 展示方式">
        <div role="group" aria-label="ETF 视图">
          <button type="button" class="secondary" data-etf-view="overview" aria-pressed="true">标的概览</button>
          <button type="button" class="secondary" data-etf-view="execution" aria-pressed="false">执行明细</button>
        </div>
        <small id="etf-quote-clock" class="etf-quote-clock"></small>
      </header>
      <div id="etf-overview"></div>
      <div id="etf-plan-summary"></div>
      <div id="etf-quote-deck"></div>
      <div id="etf-workbench" hidden></div>
    </section>
    <details class="card etf-data-details"><summary>数据来源</summary><div id="etf-governance-content"></div></details>
  `);
}

// 2026-08-18: gold-standard governance card for the A股 ETF page.
// Mirrors the gold-allocation DATA GOVERNANCE layout: a header column with
// muted background + bordered-right, and a 3–4 column item grid showing
// the quote source, equity-curve source, cache state, and plan status.
function governanceSourceItem(label, entry, { dotTone } = {}) {
  const state = entry?.state || "missing";
  return {
    label,
    value: entry?.value || "未配置",
    detail: entry?.detail || "—",
    state,
    tone: dotTone || defaultToneForState(state),
  };
}

function renderGovernance() {
  const payload = latestPayload || {};
  const eqMeta = equityCurveCache?.meta || {};

  // Quote source
  const sourceStatus = payload.source_status || "ok";
  const cacheStatus = payload.cache_status || "live";
  const sourceLabel = sourceStatusLabel(payload);
  const updatedAt = payload.updated_at || payload.generated_at || payload.data_timestamp;
  const quoteAge = updatedAt
    ? formatAgeShort((Date.now() - new Date(updatedAt).getTime()) / 1000)
    : "尚未更新";
  const quoteState = sourceStatus === "ok" ? "fresh"
    : sourceStatus === "partial" ? "degraded"
    : sourceStatus === "error" ? "missing" : "degraded";

  // Equity curve source
  const eqSource = equitySourceLabel(eqMeta.data_source);
  const eqFetchedAt = eqMeta.fetched_at;
  const eqAge = eqFetchedAt
    ? formatAgeShort((Date.now() - new Date(eqFetchedAt).getTime()) / 1000)
    : null;
  const eqSourceState = eqMeta.source_status === "ok" ? "fresh"
    : ["partial", "stale"].includes(eqMeta.source_status) ? "degraded"
    : eqMeta.source_status ? "missing" : "missing";

  // Plan status
  const planState = latestPlan ? "fresh" : "missing";

  // 快照时间 — 参考 gold-allocation 设计
  const snapshotAt = updatedAt || eqFetchedAt;
  const snapshotState = snapshotAt ? "fresh" : "missing";

  const items = [
    governanceSourceItem("行情数据源", { value: sourceLabel, detail: quoteAge, state: quoteState }, { dotTone: quoteState === "fresh" ? "info" : quoteState === "degraded" ? "warning" : "danger" }),
    governanceSourceItem("净值数据", { value: eqSourceState === "missing" ? "等待数据" : eqSource, detail: eqAge ? eqAge : "尚未拉取", state: eqSourceState }, { dotTone: eqSourceState === "fresh" ? "info" : "warning" }),
    governanceSourceItem("执行计划", { value: planState === "fresh" ? "计划已生成" : "等待计划", detail: planState === "fresh" ? `${(latestPlan?.orders || []).length} 笔指令` : "输入持仓后生成", state: planState }, { dotTone: planState === "fresh" ? "info" : "warning" }),
    governanceSnapshotItem(snapshotAt),
  ];

  // Count ready sources for the header summary
  const readyCount = [quoteState === "fresh", eqSourceState === "fresh", planState === "fresh"].filter(Boolean).length;
  const totalSources = 3;

  return renderGovernanceLedger({
    variant: "ashare_etf",
    readyCount,
    totalCount: items.length,
    items,
  });
}

// 参考 gold-allocation 的 governanceSnapshotItem
function governanceSnapshotItem(snapshotAt) {
  const ready = !!snapshotAt;
  const observed = ready ? formatSnapshotTime(snapshotAt) : "—";
  return {
    label: "快照时间",
    value: observed,
    // UI3-COPY-002: 新旧程度统一走 core/freshness.js 的 TTL→措辞映射。
    detail: ready ? snapshotFreshnessDetail(snapshotAt) : "尚未生成有效快照",
    state: ready ? "fresh" : "missing",
    slot: "snapshot",
  };
}

function formatAgeShort(seconds) {
  // UI3-COPY-002: 相对时间措辞统一走 core/freshness.js 的 formatAge。
  const age = formatAge(Number(seconds));
  return age ? `${age}更新` : "更新时间未知";
}

// ---------------------------------------------------------------------------
// ETF equity curve module
//
// Two modes (toggled in the UI):
//   - simulation (default): replay the 资金投入 strategy (定稿 2026-08-06):
//     initial build at the confirmed target weights, then monthly DCA
//     (only-buys, under-allocated first) + quarter-end bandwidth review.
//   - holdings: faithful mark-to-market replay of the user's current
//     portfolio from a chosen start day to today (existing endpoint,
//     kept for users who want to see their actual PnL).
// ---------------------------------------------------------------------------

let equityCurveController = null;
let equityCurveCache = null;
let equityCurveSignature = null;
let equityCurveMode = "simulation";
// 模拟和执行区共用同一个定投频率;旧版保存的周度模式由 readSavedState 兼容。
let equityCurveFrequency = state.mode === "monthly_dca_quarterly_rebalance" ? "month" : "week";

function _todayIso() {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date());
  const values = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  return `${values.year}-${values.month}-${values.day}`;
}

function _defaultEquityFromDate() {
  const today = new Date();
  const oneYear = new Date(today.getFullYear() - 1, today.getMonth(), today.getDate());
  return oneYear.toISOString().slice(0, 10);
}

function _buildSimulationPayload() {
  const monthRaw = document.getElementById("etf-equity-from-month")?.value;
  // On the very first discovery call (no user input yet, no cache), ask
  // for a wide window so the backend can find the complete seven-ETF basket.
  // Subsequent calls use the actual input value.
  let fromMonth;
  if (monthRaw) {
    fromMonth = monthRaw;
  } else if (equityCurveCache?.meta?.basket_listing_start) {
    fromMonth = String(equityCurveCache.meta.basket_listing_start).slice(0, 7);
  } else {
    fromMonth = "2020-01";  // discovery: ask wide, backend narrows via meta
  }
  // Convert YYYY-MM → first day of month for the API
  const fromMonthIso = `${fromMonth}-01`;
  // 初始建仓资金 + 每期定投金额: read the inputs, fall back to the defaults
  // (10000 / 1000) when absent or non-finite.
  const capitalRaw = document.getElementById("etf-equity-initial-capital")?.value;
  let initialCapital = "10000";
  if (capitalRaw !== undefined && capitalRaw !== "") {
    const parsed = Number(capitalRaw);
    if (Number.isFinite(parsed) && parsed > 0) {
      initialCapital = String(Math.round(parsed));
    }
  }
  const monthlyRaw = document.getElementById("etf-equity-monthly-amount")?.value;
  let periodAmount = "1000";
  if (monthlyRaw !== undefined && monthlyRaw !== "") {
    const parsed = Number(monthlyRaw);
    if (Number.isFinite(parsed) && parsed >= 0) {
      periodAmount = String(Math.round(parsed));
    }
  }
  // 定投频率: 月定投(默认) 或 周定投 — 只是资金到账频率的区别(说明书§2.2/表0)。
  let frequency = "month";
  if (equityCurveFrequency === "week" || equityCurveFrequency === "month") {
    frequency = equityCurveFrequency;
  } else {
    const freqEl = document.getElementById("etf-equity-frequency");
    if (freqEl) {
      const v = freqEl.dataset.frequency || freqEl.dataset.value;
      if (v === "week" || v === "month") frequency = v;
    }
  }
  // Read the rebalance offset input (number of trading days between
  // month-end DCA and quarter-end bandwidth review). The spec says the
  // review happens on the funding day or the next 1–2 trading days, so
  // clamp to the backend range [0, 5]. Empty / NaN falls back to 0.
  const offsetInput = document.getElementById("etf-equity-offset-days")?.value;
  let rebalanceOffsetDays = state.rebalanceOffsetDays;
  if (offsetInput !== undefined && offsetInput !== "") {
    const parsed = Number(offsetInput);
    if (Number.isFinite(parsed)) {
      rebalanceOffsetDays = Math.max(0, Math.min(5, Math.round(parsed)));
    }
  }
  return {
    from_month: fromMonthIso,
    to_date: _todayIso(),
    params: {
      initial_capital: initialCapital,
      period_amount: periodAmount,
      frequency,
      // 完整策略(2026-08-07):每周资金按 HALO:现金流 = cashflow_ratio:1
      // 拆分(默认 6:1)。6/7 投入 HALO 六只(周定投+季末带宽调仓),1/7
      // 投入现金流 ETF(159201,周定投只买不卖、永不调仓)。
      cashflow_ratio: 6,
      lot_size: 100,
      // Target weights / bandwidth / fees stay at the backend defaults
      // (研究确认的表1 权重;带宽 max(权重×20%, 2.5pp);佣金万2.5、最低
      // 佣金 5 元、滑点 0.1%) — the UI intentionally doesn't re-expose
      // the research knobs, per spec §7 (研究测算不进入正式执行文件).
      rebalance_offset_days: rebalanceOffsetDays,
    },
  };
}

function _buildEquityPayload() {
  const positions = [];
  for (const etf of HALO_ETFS) {
    const saved = state.positions[etf.symbol] || { shares: 0, costPrice: 0 };
    if (Number(saved.shares) > 0) {
      positions.push({
        symbol: etf.symbol,
        code: etf.code,
        shares: Number(saved.shares),
        cost_price: String(saved.costPrice ?? 0),
      });
    }
  }
  const cashflow = state.positions[CASHFLOW_ETF.symbol] || { shares: 0, costPrice: 0 };
  if (Number(cashflow.shares) > 0) {
    positions.push({
      symbol: CASHFLOW_ETF.symbol,
      code: CASHFLOW_ETF.code,
      shares: Number(cashflow.shares),
      cost_price: String(cashflow.costPrice ?? 0),
    });
  }
  const fromDateRaw = document.getElementById("etf-equity-from-date")?.value;
  return {
    from_date: fromDateRaw || _defaultEquityFromDate(),
    to_date: _todayIso(),
    // Planned contributions are not an account balance. Only explicitly
    // entered holdings cash participates in the historical replay.
    cash: state.holdingsCash || "0",
    positions,
  };
}

function _equityHistoryMissing(summary, meta, mode) {
  // 2026-09-04 (ui-audit P1#5) / 解耦批视觉修缮：missing 的判定单处维护，
  // 摘要卡与图表占位共用，避免两处口径漂移。
  const missingSymbols = meta?.symbols_missing?.length ?? 0;
  const knownSymbols = (meta?.symbols_with_data?.length ?? 0) + missingSymbols;
  const totalSymbols = (meta?.symbols?.length) || knownSymbols;
  return (
    meta?.source_status === "missing" ||
    (missingSymbols > 0 && totalSymbols > 0 && missingSymbols >= totalSymbols) ||
    (mode === "holdings"
      ? (summary?.days_observed ?? 0) === 0
      : ((summary?.months_simulated ?? 0) === 0 && Number(summary?.final_total_value ?? 0) === 0 && Number(summary?.final_cost_value ?? 0) === 0))
  );
}

function _simulationCalendarMonths(data) {
  // Older cached responses counted snapshots in "months_simulated";
  // derive the inclusive calendar span to remain compatible with them.
  const series = Array.isArray(data?.series) ? data.series : [];
  const labels = Array.isArray(data?.months) ? data.months : [];
  const first = String(series[0]?.date || labels[0] || "");
  const last = String(series.at(-1)?.date || labels.at(-1) || "");
  const parse = (value) => {
    const match = /^(\d{4})-(\d{2})/.exec(value);
    if (!match || Number(match[2]) < 1 || Number(match[2]) > 12) return null;
    return Number(match[1]) * 12 + Number(match[2]);
  };
  const start = parse(first);
  const end = parse(last);
  return start !== null && end !== null && end >= start ? end - start + 1 : 0;
}

function _renderEquitySummaryCards(summary, meta, mode, data) {
  // 2026-09-04 (ui-audit P1#5): when history is missing the summary must
  // not present fabricated zeros as if a simulation ran (§1.2/§7.10).
  // Missing = every tracked symbol lacks data, or the backend marked the
  // source missing/unavailable with no simulated months at all.
  const missingSymbols = meta?.symbols_missing?.length ?? 0;
  const historyMissing = _equityHistoryMissing(summary, meta, mode);
  if (historyMissing) {
    const noCommonDate = mode === "holdings" && (data?.warnings || []).some((warning) =>
      String(warning).startsWith("持仓没有共同可用行情日期"));
    return `
      <div class="etf-equity-awaiting">
        <p class="etf-equity-awaiting-title">等待历史数据</p>
        <p>${mode === "holdings" ? "持仓回放尚未生成" : "模拟结果尚未生成"}：${noCommonDate ? "持仓在所选区间没有共同可用行情。" : missingSymbols > 0 ? `${missingSymbols} 个 ETF 缺少历史数据（${escapeHtml((meta.symbols_missing || []).join(", "))}）。` : mode === "simulation" && !meta.replay_start && (meta.symbols_with_data?.length || 0) >= 7 ? "七只 ETF 在所选区间没有共同可用行情。" : "历史数据仍在抓取或尚未就绪。"}</p>
      </div>
    `;
  }
  if (mode === "simulation") {
    const rebalances = summary.rebalance_count ?? 0;
    const topups = summary.quarterly_topup_count ?? 0;
    const months = _simulationCalendarMonths(data);
    const comparisonReady = ["etf-simulation-decimal-input-v5", "etf-simulation-decimal-input-v6"].includes(meta.calculation_version);
    const drawdownReady = meta.calculation_version === "etf-simulation-decimal-input-v6"
      && ["complete", "partial"].includes(meta.drawdown_status) && summary.max_drawdown_pct != null;
    const drawdownNote = !drawdownReady
      ? "净值数据不足或旧口径，请更新后重算"
      : meta.drawdown_status === "partial"
        ? `缺 ${meta.drawdown_missing_dates?.length ?? 0} 日行情，可能低估`
        : "排除定投入金，含假设费用";
    // 2026-08-07: 5 stats in one row. 累计投入 promotes from a sub-line
    // on the strategy card to its own headline stat — it is the
    // denominator for every return metric and deserves first-class
    // visibility. The strategy card drops the redundant 累计投入 figure
    // from its sub (keeps 现金 + 调仓次数) so the two cards don't echo.
    const cards = [
      {
        label: "策略权益",
        value: money(summary.final_total_value),
        sub: `现金 ${money(summary.final_cash_value)} · ${rebalances} 次调仓 · ${topups} 次季末加码`,
      },
      {
        label: "策略累计投入",
        value: money(summary.final_cost_value),
        // 包含初始建仓，按实际区间涉及的自然月计算。
        sub: months > 0
          ? `区间月均（含初始建仓）${money(Number(summary.final_cost_value) / months)} · ${months} 个自然月`
          : "区间月份未知",
      },
      {
        label: "现金流ETF 权益",
        value: money(summary.final_cashflow_value),
        sub: `份额 ${summary.final_cashflow_shares ?? 0} · 池内现金 ${money(summary.final_cashflow_cash)}`,
      },
      {
        label: "一次性投入 权益",
        value: money(summary.lump_sum_final_value),
        sub: months > 0 ? `区间 ${months} 个自然月` : "区间月份未知",
      },
      {
        label: "期末权益差额",
        value: comparisonReady
          ? money(Number(summary.final_total_value) - Number(summary.lump_sum_final_value)) : "暂不可比",
        sub: comparisonReady
          ? "策略减一次性；一次性为期初已有全部资金的事后假设" : "旧计算口径不同，请更新后重算",
      },
      {
        label: "净值最大回撤",
        value: drawdownReady ? pct(summary.max_drawdown_pct) : "暂不可用",
        sub: drawdownNote,
      },
    ];
    return cards
      .map(
        (c) => `
          <span class="etf-equity-stat">
            <small>${escapeHtml(c.label)}</small>
            <strong>${escapeHtml(c.value)}</strong>
            <em>${escapeHtml(c.sub)}</em>
          </span>
        `,
      )
      .join("");
  }
  // holdings (legacy equity curve)
  const partialHoldings = (meta?.symbols_missing?.length ?? 0) > 0;
  const drawdownDetail = summary.max_drawdown_pct != null && Number(summary.max_drawdown_pct) === 0
    ? "区间未观察到回撤"
    : summary.drawdown_peak_value != null && summary.drawdown_trough_value != null
      ? `峰 ${money(summary.drawdown_peak_value)}（${summary.drawdown_peak_date || "日期未知"}） · 谷 ${money(summary.drawdown_trough_value)}（${summary.drawdown_trough_date || "日期未知"}）`
      : `区间最高 ${money(summary.peak_total_value)} · 区间最低 ${money(summary.trough_total_value)}`;
  const cards = [
    {
      label: partialHoldings ? "已覆盖持仓权益" : "当前总权益",
      value: money(summary.current_total_value),
      sub: partialHoldings ? "部分持仓缺少行情，不代表完整账户" : `起 ${money(summary.starting_total_value)}`,
    },
    {
      label: partialHoldings ? "已覆盖部分收益率" : "累计收益率",
      value: pct(summary.total_return_pct),
      sub: `区间 ${summary.days_observed} 个交易日`,
    },
    {
      label: partialHoldings ? "已覆盖部分最大回撤" : "最大回撤",
      value: pct(summary.max_drawdown_pct),
      sub: drawdownDetail,
    },
  ];
  return cards
    .map(
      (c) => `
        <span class="etf-equity-stat">
          <small>${escapeHtml(c.label)}</small>
          <strong>${escapeHtml(c.value)}</strong>
          <em>${escapeHtml(c.sub)}</em>
        </span>
      `,
    )
    .join("");
}

function equitySourceLabel(source) {
  return ({
    eastmoney_kline: "东方财富",
    eastmoney_direct: "东方财富",
    sina_kline: "新浪",
    sina_quote: "新浪",
    csv_import: "手动导入",
    mixed: "多来源",
    unknown: "来源不明",
  })[source] || source || "来源不明";
}

function _renderEquityCaption(meta, warnings, mode) {
  const details = Object.entries(meta.history_sources || {}).map(([code, entry]) => {
    const incomplete = entry.unattributed_bars ? "，部分历史来源未核验" : "";
    const bases = (entry.price_adjustments || []).map((value) => ({
      unadjusted: "未复权", forward_adjusted: "前复权", backward_adjusted: "后复权",
    })[value] || "复权未确认").join("、");
    return `${code}：${equitySourceLabel(entry.latest_source)}${bases ? `（${bases}）` : ""}${incomplete}`;
  }).join("；");
  const source = `<span${details ? ` title="${escapeHtml(details)}"` : ""}>${escapeHtml(equitySourceLabel(meta.data_source))}</span>`;
  // 解耦批视觉修缮（2026-10-11）：预热态 meta 还没有 coverage/fetched，
  // 直接插值会把原始 `undefined` 渲染给用户；缺省时显式给"—"。
  const coverage =
    meta.coverage_start && meta.coverage_end
      ? `${meta.coverage_start} → ${meta.coverage_end}`
      : "—";
  const fetched = meta.fetched_at ? escapeHtml(formatDateTime(meta.fetched_at)) : "—";
  const valuationStart = mode === "holdings" && meta.valuation_start
    ? ` · 实际估值从 ${escapeHtml(meta.valuation_start)} 开始` : "";
  const missing = meta.missing_dates?.length
    ? ` · 缺失 ${meta.missing_dates.length} 个交易日(沿用前日净值)`
    : "";
  const missingSymbols = meta.symbols_missing?.length
    ? ` · ${meta.symbols_missing.length} 个 ETF 无数据: ${escapeHtml(meta.symbols_missing.join(", "))}`
    : "";
  const incompleteHistory = (warnings || []).find((item) => String(item).startsWith("历史行情未同步") || String(item).startsWith("七只 ETF 在所选区间"));
  const warn = incompleteHistory
    ? ` · ${escapeHtml(incompleteHistory)}`
    : (warnings && warnings.length) ? ` · 警告 ${warnings.length} 条` : "";
  const basisCaveat = ({
    unadjusted: " · 未复权价格，不计分红及份额变化",
    forward_adjusted: " · 前复权旧口径，等待更新为未复权",
    backward_adjusted: " · 后复权旧口径，等待更新为未复权",
    mixed: " · 历史复权口径不一致",
    unknown: " · 历史复权口径待核验",
  })[meta.price_basis] || "";
  const unknownCaveat = Object.values(meta.history_sources || {}).some((item) => item.unattributed_bars)
    ? " · 部分历史来源或复权未知" : "";
  const valuation = meta.valuation_kind === "intraday_quote"
    ? ` · 盘中估值 ${escapeHtml((meta.valuation_sources || []).map(equitySourceLabel).join("、"))}，报价截至 ${escapeHtml(formatDateTime(meta.valuation_observed_at))}`
    : meta.intraday_quote_unavailable ? " · 盘中报价暂不可用，显示最近收盘价" : " · 最近可用收盘价";
  return `数据源 ${source} · 历史覆盖 ${coverage}${valuationStart} · 缓存更新 ${fetched}${valuation}${missing}${missingSymbols}${warn}${basisCaveat}${unknownCaveat}`;
}

// Read the CURRENT equity-control input values before the section is rebuilt
// from innerHTML. Returns null for a control that doesn't exist yet (first
// render / mode not active), so callers fall back to their defaults. This
// preserves user edits across the post-fetch re-render instead of silently
// resetting them to the template literals.
function _captureEquityInputValues(root) {
  const get = (id) => {
    const el = root?.querySelector ? root.querySelector(`#${id}`) : null;
    return el ? el.value : null;
  };
  return {
    fromMonth: get("etf-equity-from-month"),
    fromDate: get("etf-equity-from-date"),
    initialCapital: get("etf-equity-initial-capital"),
    periodAmount: get("etf-equity-monthly-amount"),
    offsetDays: get("etf-equity-offset-days"),
  };
}

function renderEquityCurve(data, mode) {
  const root = document.getElementById("etf-equity-curve");
  if (!root) return;
  mode = mode || equityCurveMode || "simulation";
  const summary = data?.summary || {};
  const meta = data?.meta || {};
  const historyMissing = _equityHistoryMissing(summary, meta, mode);
  const comparisonReady = ["etf-simulation-decimal-input-v5", "etf-simulation-decimal-input-v6"].includes(meta.calculation_version);
  const feeNote = meta.commission_rate == null || meta.min_commission == null || meta.slippage_rate == null
    ? ""
    : `假设佣金万 ${formatNumber(Number(meta.commission_rate) * 10000, 2)}、每笔最低 ${money(meta.min_commission)} 元、单边滑点千 ${formatNumber(Number(meta.slippage_rate) * 1000, 2)}。`;
  const sourceStatus = meta.source_status || "ok";
  const statusHint =
    sourceStatus === "ok"
      ? ""
      : sourceStatus === "partial"
        ? "数据不完整"
        : sourceStatus === "stale"
          ? "历史数据待更新"
        : "等待历史数据";

  // Preserve the user's typed control values across re-renders. This section
  // is rebuilt from innerHTML on every response, so read the CURRENT inputs
  // first and reuse them as the new defaults — otherwise the hard-coded
  // template values (10000 / 1000 / 0) silently discard whatever the user
  // entered for 初始建仓 / 每期定投 / 调仓延后.
  const prevInputs = _captureEquityInputValues(root);

  // Default input values from cache or sensible default.
  // Simulation mode: the input defaults to the backend's
  // ``halos_listing_start`` (the first trading day EVERY HALO ETF has
  // data — the six-all-present day, e.g. 2023-07). On the very first
  // render there is no cache yet, so the input is left EMPTY and
  // ``_buildSimulationPayload`` issues a wide discovery call
  // (from_month 2020-01) to learn that date; once the meta arrives the
  // next render fills the input with it and a follow-up fetch replays
  // from there (see loadEquityCurve).
  const haloListing = equityCurveCache?.meta?.basket_listing_start
    ? String(equityCurveCache.meta.basket_listing_start).slice(0, 7)
    : null;
  const fromMonthDefault = (prevInputs.fromMonth || "")
    || haloListing
    || (equityCurveCache?.from_month
      ? equityCurveCache.from_month.slice(0, 7)
      : "");
  const fromDateDefault = prevInputs.fromDate
    || equityCurveCache?.from_date
    || _defaultEquityFromDate();
  // Money controls: keep the user's edits (captured above); fall back to the
  // spec defaults only when the input didn't exist yet (first render).
  const capitalDefault = prevInputs.initialCapital !== null
    ? prevInputs.initialCapital
    : "10000";
  const periodDefault = prevInputs.periodAmount !== null
    ? prevInputs.periodAmount
    : "1000";
  const offsetDefault = prevInputs.offsetDays !== null
    ? prevInputs.offsetDays
    : String(state.rebalanceOffsetDays);

  root.innerHTML = `
    <div class="card etf-equity-curve">
      <header class="etf-equity-head">
        <div>
          <h2>${mode === "simulation" ? "HALO & 现金流 ETF" : "自选起始日 → 至今的权益轨迹"}</h2>
        </div>
        <div class="etf-equity-controls">
          <div class="etf-equity-mode">
            <button type="button" class="etf-equity-mode-btn ${mode === "simulation" ? "is-active" : ""}"
                    data-equity-mode="simulation" id="etf-equity-mode-simulation">策略模拟</button>
            <button type="button" class="etf-equity-mode-btn ${mode === "holdings" ? "is-active" : ""}"
                    data-equity-mode="holdings" id="etf-equity-mode-holdings">持仓回放</button>
          </div>
          ${
            mode === "simulation"
              ? `
          <label class="etf-equity-from">
            <span>起始月份</span>
            <input type="month" id="etf-equity-from-month"
                   min="2020-01" max="${escapeHtml(_todayIso().slice(0, 7))}"
                   step="any"
                   value="${escapeHtml(fromMonthDefault)}">
          </label>
          <label class="etf-equity-from">
            <span>初始建仓(元)</span>
            <input type="number" id="etf-equity-initial-capital"
                   min="1" step="100" value="${escapeHtml(capitalDefault)}"
                   title="首次批准投入的资金,按目标权重一次性建仓(说明书 §2.1)。">
          </label>
          <label class="etf-equity-from">
            <span>每期定投(元)</span>
            <input type="number" id="etf-equity-monthly-amount"
                   min="0" step="100" value="${escapeHtml(periodDefault)}"
                   title="每期定投金额(周/月);按 6:1 拆分:6/7 投入 HALO 六只(周定投+季末调仓),1/7 投入现金流 ETF(159201,只买不卖)。">
          </label>
          <label class="etf-equity-from">
            <span>定投频率</span>
            <button class="dropdown etf-equity-freq-btn"
                    id="etf-equity-frequency"
                    data-dropdown-id="etf-equity-frequency"
                    type="button"
                    aria-label="定投频率"
                    aria-haspopup="listbox"
                    aria-expanded="false">
              <span class="dropdown-icon" data-slot="icon" hidden></span>
              <span class="dropdown-label">${equityCurveFrequency === "week" ? "周定投" : "月定投"}</span>
              <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
            </button>
          </label>
          <label class="etf-equity-offset">
            <span>调仓延后(交易日)</span>
            <input type="number" id="etf-equity-offset-days"
                   min="0" max="5" step="1"
                   value="${escapeHtml(offsetDefault)}"
                   title="季末定投计入后,带宽复核可延后 0–2 个交易日;不机械等 5/10 日(说明书 §5.6)。">
          </label>`
              : `
          <label class="etf-equity-from">
            <span>起始日</span>
            <input type="date" id="etf-equity-from-date"
                   min="2020-01-01" max="${escapeHtml(_todayIso())}"
                   step="any"
                   value="${escapeHtml(fromDateDefault)}">
          </label>
          <label class="etf-equity-from">
            <span>持仓现金(元)</span>
            <input type="number" id="etf-holdings-cash" min="0" step="0.01"
                   placeholder="未填写" value="${escapeHtml(state.holdingsCash)}">
          </label>`
          }
          <button type="button" class="primary-action" id="etf-equity-generate">
            生成曲线
          </button>
        </div>
        ${mode === "simulation" ? (comparisonReady ? `<p class="etf-equity-strategy-note">${meta.replay_start ? `实际回测起始 ${escapeHtml(meta.replay_start)}。` : "从七只 ETF 共同有行情后开始。"}初始资金与每期定投均按 HALO 与现金流 ETF 6:1 分配；${equityCurveFrequency === "week" ? "周定投在本周结束后" : "月定投在本月结束后"}计入。两组均按整手和相同费用假设计算，仅反映价格变化，不含分红。${escapeHtml(feeNote)}</p>${historyMissing ? "" : `<p class="etf-equity-strategy-note">一次性投入是假设期初已有整个区间最终投入的全部资金，属于事后对照；中途的投入时点不同，不代表真实交易。</p>`}` : `<p class="etf-equity-strategy-note">当前为旧计算口径，配置及费用不一致；请更新后重算，暂不可比较。</p>`) : `<p class="etf-equity-strategy-note">按当前填写的持仓份额和现金回看价格，不含实际交易及分红；未填写的现金不计入。</p>`}
        ${mode === "simulation" && meta.calculation_version === "etf-simulation-decimal-input-v6" && !historyMissing ? `<p class="etf-equity-strategy-note">曲线是包含定投的账户权益；净值回撤排除新增投入，按每日价格及可用的盘中估值计算。</p>` : ""}
      </header>
      <div class="etf-equity-stats ${mode === "simulation" ? "is-simulation" : ""}">
        ${_renderEquitySummaryCards(summary, meta, mode, data)}
      </div>
      ${historyMissing ? "" : `<div class="etf-equity-canvas-wrap">
        <canvas id="etf-equity-canvas" height="300" role="img" aria-label="${mode === "simulation" ? "ETF 策略权益、累计投入与一次性投入权益对比图" : "当前持仓按历史价格的权益图"}"></canvas>
      </div>`}
      <p class="etf-equity-caption">${_renderEquityCaption(meta, data?.warnings || [], mode)}${statusHint ? ` · <strong>${escapeHtml(statusHint)}</strong>` : ""}</p>
      <div id="etf-equity-status"></div>
    </div>
  `;

  // Wire buttons
  const generateBtn = document.getElementById("etf-equity-generate");
  if (generateBtn) {
    generateBtn.addEventListener("click", () => void loadEquityCurve());
  }
  const modeButtons = document.querySelectorAll(".etf-equity-mode-btn");
  modeButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextMode = btn.getAttribute("data-equity-mode");
      if (nextMode && nextMode !== equityCurveMode) {
        equityCurveMode = nextMode;
        equityCurveCache = null;
        equityCurveSignature = null;
        // Re-render shell (with empty cache for the new mode) and fetch
        renderEquityCurve(equityCurveCache, equityCurveMode);
        void loadEquityCurve();
      }
    });
  });
  if (mode === "simulation") {
    const monthInput = document.getElementById("etf-equity-from-month");
    if (monthInput) {
      monthInput.addEventListener("change", () => void loadEquityCurve());
    }
    const capitalInput = document.getElementById("etf-equity-initial-capital");
    if (capitalInput) {
      capitalInput.addEventListener("change", () => void loadEquityCurve());
    }
    const monthlyInput = document.getElementById("etf-equity-monthly-amount");
    if (monthlyInput) {
      monthlyInput.addEventListener("change", () => void loadEquityCurve());
    }
    const freqInput = document.getElementById("etf-equity-frequency");
    if (freqInput) {
      mountDropdown(freqInput, {
        items: [
          { value: "month", label: "月定投" },
          { value: "week", label: "周定投" },
        ],
        value: equityCurveFrequency,
        placeholder: "选择频率",
        onChange: (v) => {
          changeStrategyFrequency(v);
        },
      });
    }
    const offsetInput = document.getElementById("etf-equity-offset-days");
    if (offsetInput) {
      offsetInput.addEventListener("change", () => {
        state.rebalanceOffsetDays = Math.max(0, Math.min(5, Math.round(Number(offsetInput.value) || 0)));
        saveState();
        void planRebalance();
        void loadEquityCurve();
      });
    }
  } else {
    const dateInput = document.getElementById("etf-equity-from-date");
    if (dateInput) {
      dateInput.addEventListener("change", () => void loadEquityCurve());
    }
    const cashInput = document.getElementById("etf-holdings-cash");
    if (cashInput) {
      cashInput.addEventListener("change", () => {
        state.holdingsCash = cashInput.value && Number(cashInput.value) >= 0 ? cashInput.value : "";
        saveState();
        void loadEquityCurve();
      });
    }
  }

  _renderEquityChart(data, mode);
  const governance = document.getElementById("etf-governance-content");
  if (governance) governance.innerHTML = renderGovernance();
}

// Color cue for the rebalance vertical-line annotation:
// - dominatedBy === "sell": more symbols sold than bought this month →
//   bearish red. The strategy was trimming overweight positions.
// - dominatedBy === "buy": more bought than sold → bullish green.
//   Strategy was topping up underweight positions.
// - dominatedBy === "neutral": equal counts or single-side → muted grey.
const REBALANCE_LINE_COLORS = {
  // §Monet palette lock: sell → --bearish (#b07558), buy → --accent (#5b8a83),
  // neutral → --neutral (#7d8893). Aligns with monitoring/analysis/btc charts.
  sell: "rgba(176, 117, 88, 0.7)",
  buy: "rgba(91, 138, 131, 0.7)",
  neutral: "rgba(125, 136, 147, 0.55)",
};

// Monet-palette tokens resolved at render time so any future theme
// retune in styles.css propagates here. Fallbacks match :root in
// styles.css (Monet-aligned palette block) so a stale computed style
// still produces a sensible colour.
const EQUITY_COLORS = {
  primary:        _monetToken("--accent", "#5b8a83"),           // --bullish / --accent
  bearish:        _monetToken("--bearish", "#b07558"),          // --bearish
  neutral:        _monetToken("--neutral", "#7d8893"),          // --neutral
  // Fill colour for the strategy-market-value area UNDER the curve
  // (changed 2026-08-07 from --bullish-soft to a neutral tone so the
  // weekly contrast bars sit on a non-tinted canvas; with a teal fill,
  // "up" bars disappeared into the fill and the strategy-vs-lump-sum
  // signal was unreadable).
  fillArea:       _monetToken("--neutral-soft", "rgba(125, 136, 147, 0.14)"),
  // Weekly contrast-bar fills use SOLID palette anchors at higher
  // alpha (0.55) so the strategy-vs-lump-sum signal is visible at
  // chart-thumbnail size. The legacy --*-soft tokens at alpha 0.18
  // were visually indistinguishable from the neutral fill area.
  weeklyUpFill:   "rgba(91, 138, 131, 0.55)",                   // 策略赢 → 青绿
  weeklyDownFill: "rgba(176, 117, 88, 0.55)",                   // 策略输 → 暖棕
  weeklyEvenFill: "rgba(125, 136, 147, 0.45)",                  // 持平 → 中性
  referenceLine:  _monetToken("--warning", "#b8924a"),          // --warning / --warm
  zeroBaseline:   _monetToken("--chart-reference-line", "rgba(83, 99, 108, 0.72)"),
};

function _buildRebalanceByDate(events) {
  // Map date-string -> { sells: [[code, notional], ...], buys: [...],
  //   dominatedBy, sellTotal, buyTotal, rationale } so the chart can
  // both colour the dashed line and surface a tooltip breakdown on hover.
  // Sells and buys are sorted by the engine's execution order:
  // sells ascending by notional (most-overweight first), buys descending
  // by notional (most-underweight first).
  const out = new Map();
  (events || [])
    .filter((e) => e && e.kind === "quarterly_rebalance")
    .forEach((e) => {
      const trades = e.rebalance_trades || {};
      const sells = Object.entries(trades)
        .filter(([, v]) => Number(v) < 0)
        .map(([code, v]) => [code, Math.abs(Number(v))])
        .sort((a, b) => b[1] - a[1]); // largest |sell| first for display
      const buys = Object.entries(trades)
        .filter(([, v]) => Number(v) > 0)
        .map(([code, v]) => [code, Number(v)])
        .sort((a, b) => b[1] - a[1]); // largest buy first for display
      let dominatedBy = "neutral";
      if (sells.length > buys.length) dominatedBy = "sell";
      else if (buys.length > sells.length) dominatedBy = "buy";
      const sellTotal = sells.reduce((acc, [, v]) => acc + v, 0);
      const buyTotal = buys.reduce((acc, [, v]) => acc + v, 0);
      out.set(String(e.date), {
        sells,
        buys,
        dominatedBy,
        sellTotal,
        buyTotal,
        rationale: e.trade_rationale || {},
      });
    });
  return out;
}

function _renderEquityChart(data, mode) {
  const canvas = document.getElementById("etf-equity-canvas");
  if (!canvas) return;
  if (typeof window.Chart === "undefined") {
    return;
  }
  destroyChartsForPage("ashare-etf-equity-");
  if (!data) return;

  // Weekly x-axis granularity: when the backend emits a weekly
  // mark-to-market trail, prefer it over the legacy monthly labels so
  // the equity curve and the weekly bars line up tick-for-tick.
  let weeklySeries = Array.isArray(data.weekly_series) && data.weekly_series.length
    ? data.weekly_series
    : null;
  let weeks = Array.isArray(data.weeks) && data.weeks.length
    ? data.weeks
    : null;

  // The weekly series keeps the final observation in each ISO week;
  // retain the earlier initial-build anchor separately when necessary.
  const anchor = Array.isArray(data.series) ? data.series[0] : null;
  if (mode === "simulation" && weeklySeries && weeks && anchor?.date && String(anchor.date) < String(weeks[0])) {
    weeklySeries = [anchor, ...weeklySeries];
    weeks = [anchor.date, ...weeks];
  }

  let labels;
  let datasets;
  let annotations = [];
  let rebalanceByDate = new Map();

  if (mode === "simulation") {
    // Prefer weekly granularity when the backend provides it (2026-08-07):
    // the equity curve, the rebalance annotations, and the weekly bars
    // all line up at weekly x-axis ticks so the user sees one bar per
    // ISO week. Falls back to monthly labels if no weekly trail is
    // present (legacy clients / cached responses).
    if (weeklySeries && weeks) {
      labels = weeks.map((d) => String(d));
    } else {
      labels = (data.months || []).map((d) => String(d));
    }
    const srcSeries = weeklySeries || data.series || [];
    const costValue = srcSeries.map((p) => Number(p.cost_value));
    // Both historical series remain visible, but their initial allocations
    // and execution assumptions differ; the gap is not a fair comparison.
    const strategyValue = srcSeries.map((p) => Number(p.total_value || 0));
    const lumpSumValue = srcSeries.map((p) => Number(p.lump_sum_value || 0));
    if (!labels.length) return;
    datasets = [
      // Full-strategy present value — --accent (Monet teal), matching the
      // headline curve colour of the monitoring/analysis/btc charts.
      lineDataset("策略权益", strategyValue, EQUITY_COLORS.primary, {
        fill: "origin",
        // 2026-08-07: switched from --bullish-soft to a neutral fill
        // (see EQUITY_COLORS.fillArea comment) so the weekly contrast
        // bars on top of the strategy curve are readable.
        backgroundColor: EQUITY_COLORS.fillArea,
        borderWidth: 2.6,
        tension: 0.18,
      }),
      // 累计投入 reference line — how much capital was actually deployed
      // (initial + every 定投), so the gap to the strategy value reads as
      // the unrealised gain. --warning (warm amber) keeps it distinct.
      lineDataset("累计投入", costValue, EQUITY_COLORS.referenceLine, {
        borderDash: [6, 4],
        borderWidth: 1.8,
        tension: 0.1,
      }),
      // Buy-and-hold benchmark — same-cash lump sum opened on from_month,
      // never rebalanced.
      // 2026-08-07: bumped to a denser stroke (--info blue, larger dash
      // gap, 2.4px width) so the curve survives the weekly-x-axis
      // view. In the legacy monthly view a 1.6px [2,3] amber dash was
      // readable; under the weekly view the lump-sum curve sits in the
      // bottom ~5% of the chart range (the cashflow-pool value starts
      // at -658, the y-axis therefore extends to ≈ -12895, and the
      // cashflow-only portion of the lump-sum value hovers within a
      // 17px band at the chart bottom) so the old thin amber dashed
      // line was invisible. The blue dash is also visually distinct
      // from the cumulative-cost line (which stays amber) so the two
      // reference lines are easy to tell apart.
      lineDataset(
        "一次性投入 权益",
        lumpSumValue,
        _monetToken("--info", "#3e6f9f"),
        {
          borderDash: [8, 5],
          borderWidth: 2.4,
          tension: 0.0,
        },
      ),
    ];
    // Annotate rebalance events with vertical dashed lines. The referenceLines
    // plugin finds the x position by label match (string compare); we pass
    // the date string verbatim so the dashed line lands on the exact
    // funding date (matches either the weekly tick or the monthly tick
    // according to the chart's x-axis granularity).
    rebalanceByDate = _buildRebalanceByDate(data.events);
    annotations = Array.from(rebalanceByDate.entries())
      .filter(([d]) => labels.includes(d))
      .map(([d, info]) => ({
        type: "verticalLine",
        axis_id: "x",
        x: d,
        color: REBALANCE_LINE_COLORS[info.dominatedBy]
          || REBALANCE_LINE_COLORS.neutral,
        width: 1.6,
        label: "调仓",
      }));
  } else {
    // Holdings (legacy equity-curve endpoint payload)
    labels = (data.labels || []).map((d) => String(d));
    const totalValue = (data.total_value || []).map((v) => Number(v));
    if (!labels.length) return;
    datasets = [
      // Holdings-mode legacy curve — same Monet teal as the DCA mode
      // so switching between simulation / holdings doesn't recolour
      // the headline curve.
      lineDataset("总权益", totalValue, EQUITY_COLORS.primary, {
        fill: "origin",
        // Same neutral fill as the simulation curve (2026-08-07) so
        // weekly contrast bars / legend swatches stay consistent
        // across modes.
        backgroundColor: EQUITY_COLORS.fillArea,
        borderWidth: 2.6,
        tension: 0.18,
      }),
    ];
  }

  // A one-date history has no line segment. Show its point and retain
  // decimal tick labels so a narrow range does not print the same integer.
  const singleObservation = labels.length === 1;
  if (singleObservation) {
    datasets = datasets.map((dataset) => ({
      ...dataset,
      pointRadius: 4,
      pointBackgroundColor: dataset.borderColor,
      fill: false,
    }));
  }

  // Do not color a strategy-vs-benchmark gap until the allocation and fee
  // assumptions have a common definition.
  const weeklyBarsItems = [];

  renderChart("ashare-etf-equity-canvas", canvas, {
    type: "line",
    // 2026-08-07: present-value view. All three datasets are money on a
    // single yuan axis — no more percent axis (the old dual-axis view paired
    // a percent axis with a yuan ``y1``; every curve now shares the yuan
    // scale so the strategy-vs-benchmark gap is directly readable).
    axes: {
      y: {
        // 元 label via ``value_format: "integer"`` — keeps the axis compact
        // using the standard ``formatChartValue`` pipeline (renders
        // ``12,482``). The prefix ¥ is added by the static guard; the
        // runtime formatter stays locale-neutral.
        profile: "raw",
        position: "left",
        value_format: "integer",
        padding_ratio: 0.06,
      },
    },
    annotations,
    weeklyBars: weeklyBarsItems,
    weeklyBarsOptions: {
      upFill: EQUITY_COLORS.weeklyUpFill,    // 策略赢 → 青绿 (alpha 0.55)
      downFill: EQUITY_COLORS.weeklyDownFill, // 策略输 → 暖棕 (alpha 0.55)
      evenFill: EQUITY_COLORS.weeklyEvenFill, // 持平 → 中性灰 (alpha 0.45)
      threshold: 0.005,                      // ±0.5% 死区
      barWidth: 0.7,                         // 占类别宽度 70%
    },
    data: { labels, datasets },
    options: {
      scales: {
        ...(singleObservation ? { y: { ticks: {
          callback: (value) => Number(value).toLocaleString("zh-CN", { maximumFractionDigits: 4 }),
        } } } : {}),
        x: {
          offset: singleObservation,
          // Keep both ends when thinning dates: automatic skipping may hide
          // the newest point and make an up-to-date curve look stale.
          afterBuildTicks(scale) {
            const ticks = scale.ticks;
            const limit = Math.min(ticks.length, Math.max(2, Math.min(10, Math.floor((scale.chart.width || 720) / 160))));
            if (ticks.length <= limit) return;
            const indexes = new Set(Array.from({ length: limit }, (_, i) => Math.round(i * (ticks.length - 1) / (limit - 1))));
            scale.ticks = ticks.filter((_, i) => indexes.has(i));
          },
          ticks: {
            autoSkip: false,
            callback(value) {
              const chartLabels = this.chart.data.labels || [];
              const text = String(chartLabels[value] ?? "");
              if (value === chartLabels.length - 1) return text;
              return /^\d{4}-\d{2}-\d{2}$/.test(text) ? text.slice(5) : text;
            },
          },
        },
      },
      // Forward the rebalance annotations to the custom ``referenceLines``
      // chart.js plugin (see charts.js:363) so the vertical dashed lines
      // actually render on the canvas. Without this explicit merge the
      // top-level ``annotations`` config only reaches the plugin when
      // the caller also passes ``axes``, which the equity curve does not.
      plugins: {
        referenceLines: { annotations },
        weeklyBars: {
          items: weeklyBarsItems,
          upFill: EQUITY_COLORS.weeklyUpFill,
          downFill: EQUITY_COLORS.weeklyDownFill,
          evenFill: EQUITY_COLORS.weeklyEvenFill,
          threshold: 0.005,
          barWidth: 0.7,
        },
        legend: { display: true, position: "bottom" },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const label = ctx.dataset.label || "";
              // Every dataset is money (元) in the present-value view.
              return `${label} ${formatNumber(ctx.parsed.y, { maximumFractionDigits: 0 })}`;
            },
            // When the hovered x lands on a rebalance month, append a
            // buy/sell breakdown so users can see which ETFs were traded.
            afterBody: (items) => {
              if (mode !== "simulation" || !items?.length) return "";
              const xLabel = String(items[0].label || "");
              const lines = [];
              const info = rebalanceByDate.get(xLabel);
              if (info) {
                lines.push("", `本次调仓 ${info.sells.length} 卖 / ${info.buys.length} 买`);
                // Show top 3 of each side; remaining count is summarised.
                info.sells.slice(0, 3).forEach(([code, v]) => {
                  lines.push(`  卖 ${code} ${formatNumber(v, { maximumFractionDigits: 0 })}`);
                });
                if (info.sells.length > 3) {
                  lines.push(`  …还有 ${info.sells.length - 3} 笔卖出`);
                }
                info.buys.slice(0, 3).forEach(([code, v]) => {
                  lines.push(`  买 ${code} ${formatNumber(v, { maximumFractionDigits: 0 })}`);
                });
                if (info.buys.length > 3) {
                  lines.push(`  …还有 ${info.buys.length - 3} 笔买入`);
                }
              }
              return lines;
            },
          },
        },
      },
    },
  });
}

function setEquityHistoryStatus(message, tone = "loading") {
  const root = document.getElementById("etf-equity-status");
  if (root) root.innerHTML = message ? statusBanner(message, tone) : "";
}

function showEquityResult(result, mode, signature) {
  const prior = equityCurveCache;
  const previousHasCurve = mode === "simulation"
    ? Array.isArray(prior?.series) && prior.series.length > 0
    : Array.isArray(prior?.total_value) && prior.total_value.length > 0;
  if (result?.meta?.price_basis === "mixed" && previousHasCurve && prior?.meta?.price_basis !== "mixed"
    && equityCurveSignature === signature) {
    renderEquityCurve(prior, mode);
    setEquityHistoryStatus("历史复权口径不一致，暂时保留上次曲线。", "warning");
    return true;
  }
  equityCurveCache = result;
  equityCurveSignature = signature;
  renderEquityCurve(result, mode);
  if (result?.meta?.price_basis === "mixed") {
    setEquityHistoryStatus("历史复权口径不一致，暂时无法生成曲线。", "warning");
  }
  return false;
}

async function trackEquityHistory(job, payload, previousSnapshot, discoveryCall, signal, signature) {
  equityHistoryTrackingSignal = signal;
  try {
    let receipt = job;
    for (let attempt = 0; attempt < 180; attempt += 1) {
      if (receipt?.status === "success" || receipt?.status === "failed") {
        // A completed receipt is not a published curve: read this request's
        // window again, which may differ from the window of a deduped job.
        const updated = await api.getEtfSimulation(payload, { signal });
        if (signal.aborted) return;
        const snapshot = updated?.meta?.history_snapshot_id;
        const changed = snapshot && !snapshot.startsWith("missing:") && snapshot !== previousSnapshot;
        const halo = updated?.meta?.basket_listing_start;
        if (changed && discoveryCall && halo) {
          const input = document.getElementById("etf-equity-from-month");
          if (input) {
            if (!input.value) input.value = String(halo).slice(0, 7);
            void loadEquityCurve();
            return;
          }
        }
        const retained = showEquityResult(updated, "simulation", signature);
        if (updated?.meta?.price_basis === "mixed") {
          setEquityHistoryStatus(retained
            ? "历史更新未完成，价格口径不一致；暂时保留上次曲线。"
            : "历史复权口径不一致，暂时无法生成曲线。", "warning");
        } else if (receipt.status === "failed") {
          const incomplete = receipt.error?.includes("replacement_incomplete");
          const truncated = receipt.error?.includes("source_history_truncated");
          setEquityHistoryStatus(incomplete
            ? "在线历史无法覆盖旧数据，已保留原数据；请检查数据来源。"
            : truncated
              ? "在线历史覆盖有限，已显示可用数据；较早区间尚未核验。"
              : "部分历史更新未完成，已保留可用数据；请稍后重试。", "warning");
        } else if (!changed) {
          setEquityHistoryStatus("当前没有新增历史，已保留现有数据。", "info");
        }
        if (receipt.status === "success" && updated?.meta?.history_refresh_job?.job_id !== job.job_id
          && ["queued", "running"].includes(updated?.meta?.history_refresh_job?.status)) {
          // A wider request may have shared the earlier job. Follow the new
          // job for this window without retrying a failed receipt recursively.
          await trackEquityHistory(updated.meta.history_refresh_job, payload, snapshot, discoveryCall, signal, signature);
        }
        return;
      }
      if (!["queued", "running"].includes(receipt?.status)) {
        setEquityHistoryStatus("历史更新状态不可用，已保留现有数据；请稍后重试。", "warning");
        return;
      }
      const progress = Number.isFinite(receipt.progress) ? ` ${receipt.progress}%` : "";
      const hasCurve = Array.isArray(equityCurveCache?.series) && equityCurveCache.series.length > 0;
      setEquityHistoryStatus(`历史数据更新中${progress}${hasCurve ? "，现有数据仍可查看。" : "，完成后将自动显示曲线。"}`);
      const delay = Math.max(250, Math.min(5000, Number(receipt.poll_after_ms) || 750));
      await waitForAbortableDelay(delay, signal);
      receipt = await api.getRefreshJob(job.job_id, { signal });
    }
    setEquityHistoryStatus("历史更新等待超时，已保留现有数据；请稍后重试。", "warning");
  } catch (error) {
    if (error?.name === "AbortError" || signal.aborted) return;
    setEquityHistoryStatus("历史更新状态暂不可用，已保留现有数据；请稍后重试。", "warning");
  } finally {
    if (equityHistoryTrackingSignal === signal) {
      equityHistoryTrackingSignal = null;
      drainEquityRefresh();
    }
  }
}

function drainEquityRefresh() {
  if (!equityRefreshQueued || equityReadPending || equityHistoryTrackingSignal || !equityCurveController
    || equityCurveController.signal.aborted) return;
  equityRefreshQueued = false;
  void loadEquityCurve({ automatic: true });
}

function requestAutomaticEquityRefresh() {
  equityRefreshQueued = true;
  drainEquityRefresh();
}

async function loadEquityCurve({ automatic = false } = {}) {
  if (automatic && (equityReadPending || equityHistoryTrackingSignal)) {
    equityRefreshQueued = true;
    return;
  }
  const statusRoot = document.getElementById("etf-equity-status");
  equityCurveController?.abort();
  const controller = new AbortController();
  equityCurveController = controller;
  equityReadPending = true;
  const signal = controller.signal;
  const isSim = equityCurveMode === "simulation";
  // First-ever render has an EMPTY from-month input → this call is the
  // wide discovery window; record it BEFORE fetching, because the response
    // handler re-renders the shell which immediately fills the input with
  // meta.halos_listing_start (making a post-hoc emptiness check useless).
  const monthInput = document.getElementById("etf-equity-from-month");
  const discoveryCall = Boolean(isSim && monthInput && !monthInput.value);
  if (statusRoot && (!automatic || !equityCurveCache)) {
    statusRoot.innerHTML = statusBanner(
      isSim ? "正在模拟 ETF 资金投入策略..." : "正在拉取 ETF 历史净值...",
      "loading",
    );
  }
  let payload;
  try {
    let result;
    if (isSim) {
      payload = _buildSimulationPayload();
      result = await api.getEtfSimulation(payload, {
        signal,
      });
    } else {
      payload = _buildEquityPayload();
      if (payload.positions.length === 0 && Number(payload.cash) === 0) {
        equityCurveCache = null;
        equityCurveSignature = null;
        renderEquityCurve(null, "holdings");
        const awaiting = document.querySelector(".etf-equity-awaiting");
        if (awaiting) {
          awaiting.querySelector(".etf-equity-awaiting-title").textContent = "请填写持仓或现金";
          awaiting.querySelector("p:not(.etf-equity-awaiting-title)").textContent = "在执行明细中填写 ETF 份额，或填写持仓现金后生成曲线。";
        }
        setEquityHistoryStatus("");
        return;
      }
      result = await api.getEtfEquityCurve(payload, {
        signal,
      });
    }
    if (signal.aborted) return;
    const signature = JSON.stringify([isSim ? "simulation" : "holdings", payload]);
    const halo = result?.meta?.basket_listing_start;
    if (discoveryCall && halo) {
      const nextInput = document.getElementById("etf-equity-from-month");
      if (nextInput) {
        // The wide discovery request exists only to find the default month.
        // Never display its longer simulation as the selected strategy.
        if (!nextInput.value) nextInput.value = String(halo).slice(0, 7);
        void loadEquityCurve();
        return;
      }
    }
    if (statusRoot) statusRoot.innerHTML = "";
    // 2026-08-15: drop the dim class so the freshly-rendered curve fades
    // back in. renderEquityCurve rewrites #etf-equity-curve innerHTML —
    showEquityResult(result, equityCurveMode, signature);
    // Discovery resolved: replay once from the six-all-present day (e.g.
    // 2023-07) so the chart starts at the first complete basket month.
    // The input is now non-empty, so the follow-up call is NOT a discovery
    // and this never loops.
    if (!initialEquityRevealPlayed) {
      const equitySection = document.getElementById("etf-equity-curve");
      if (equitySection) {
        revealStagger(equitySection);
        initialEquityRevealPlayed = true;
      }
    }
    if (isSim && result?.meta?.history_refresh_job) {
      void trackEquityHistory(
        result.meta.history_refresh_job,
        payload,
        result.meta.history_snapshot_id,
        discoveryCall,
        signal,
        signature,
      );
    }
  } catch (error) {
    if (error?.name === "AbortError") return;
    console.error("ashare-etf:equity-curve:error", error);
    const failedSignature = payload && JSON.stringify([isSim ? "simulation" : "holdings", payload]);
    if (failedSignature && failedSignature !== equityCurveSignature) {
      // An earlier curve cannot represent the newly submitted parameters.
      equityCurveCache = null;
      equityCurveSignature = null;
      renderEquityCurve(null, equityCurveMode);
      const awaiting = document.querySelector(".etf-equity-awaiting");
      if (awaiting) {
        awaiting.querySelector(".etf-equity-awaiting-title").textContent = "无法生成曲线";
        awaiting.querySelector("p:not(.etf-equity-awaiting-title)").textContent = "请调整输入后重试。";
      }
    }
    let message = error?.message || "unknown";
    try {
      const detail = JSON.parse(message)?.detail;
      if (typeof detail === "string") message = detail;
    } catch { /* Non-JSON transport errors are already readable. */ }
    setEquityHistoryStatus(`曲线拉取失败：${message}`, "warning");
  } finally {
    if (equityCurveController === controller) {
      equityReadPending = false;
      drainEquityRefresh();
    }
  }
}

function renderOverview() {
  return `
    <div id="etf-status"></div>
  `;
}

function localPosition(symbol) {
  return state.positions[symbol] || { shares: 0, costPrice: "0", currentPrice: "" };
}

function renderExecutionRows() {
  const planRows = new Map((latestPlan?.rows || []).map((row) => [row.symbol, row]));
  const haloRows = HALO_ETFS.map((item) => {
    const saved = localPosition(item.symbol);
    const row = planRows.get(item.symbol);
    const price = currentPriceFor(item);
    const action = row?.action || "HOLD";
    return `
      <tr>
        <td>
          <strong>${escapeHtml(item.name)}</strong>
        </td>
        <td><input class="etf-cell-input" data-field="shares" data-symbol="${escapeHtml(item.symbol)}" type="number" min="0" step="100" value="${escapeHtml(saved.shares ?? 0)}" aria-label="持仓份额：${escapeHtml(item.name)}" /></td>
        <td><input class="etf-cell-input" data-field="costPrice" data-symbol="${escapeHtml(item.symbol)}" type="number" min="0" step="0.001" value="${escapeHtml(saved.costPrice ?? 0)}" aria-label="成本价：${escapeHtml(item.name)}" /></td>
        <td><span class="etf-locked-price">${price ? money(price, 3) : "-"}</span></td>
        <td class="etf-action-cell"><span class="status-chip ${sideClass(action)}">${sideLabel(action)}</span></td>
        <td class="etf-number-cell">${row?.trade_shares ? formatNumber(row.trade_shares, 0) : "-"}</td>
        <td class="etf-number-cell">${row?.trade_shares ? money(row.estimated_trade_amount) : "-"}</td>
        <td class="etf-number-cell">${pct(row?.before_weight)}</td>
        <td class="etf-number-cell">${pct(row?.target_weight)}</td>
        <td class="etf-number-cell ${etfStateTextClass(row?.state)}">${pct(row?.after_deviation)}</td>
      </tr>
    `;
  }).join("");
  const item = CASHFLOW_ETF;
  const saved = localPosition(item.symbol);
  const price = currentPriceFor(item);
  const contribution = latestPlan?.contribution;
  const shares = Number(contribution?.cashflow_shares || 0);
  const action = shares > 0 ? "BUY" : "HOLD";
  return `${haloRows}
    <tr>
      <td><strong>${escapeHtml(item.name)}</strong></td>
      <td><input class="etf-cell-input" data-field="shares" data-symbol="${escapeHtml(item.symbol)}" type="number" min="0" step="100" value="${escapeHtml(saved.shares ?? 0)}" aria-label="持仓份额：${escapeHtml(item.name)}" /></td>
      <td><input class="etf-cell-input" data-field="costPrice" data-symbol="${escapeHtml(item.symbol)}" type="number" min="0" step="0.001" value="${escapeHtml(saved.costPrice ?? 0)}" aria-label="成本价：${escapeHtml(item.name)}" /></td>
      <td><span class="etf-locked-price">${price ? money(price, 3) : "-"}</span></td>
      <td class="etf-action-cell"><span class="status-chip ${sideClass(action)}">${sideLabel(action)}</span></td>
      <td class="etf-number-cell">${shares ? formatNumber(shares, 0) : "-"}</td>
      <td class="etf-number-cell">${shares ? money(contribution.cashflow_estimated_total ?? contribution.cashflow_estimated_amount) : "-"}</td>
      <td class="etf-number-cell">-</td><td class="etf-number-cell">不参与调仓</td><td class="etf-number-cell">-</td>
    </tr>`;
}

function renderPlanSummary() {
  const summary = latestPlan?.deviation_summary || {};
  const cash = latestPlan?.cash || {};
  const portfolio = latestPlan?.portfolio || {};
  const warnings = latestPlan?.warnings || [];
  const contribution = latestPlan?.contribution;
  const costRules = latestPlan?.execution_constraints;
  const commissionBasis = costRules?.fee_rate == null ? "—" : formatNumber(Number(costRules.fee_rate) * 10000, 2);
  const slippageBasis = costRules?.slippage_rate == null ? "—" : formatNumber(Number(costRules.slippage_rate) * 1000, 2);
  const cashflowPlan = contribution?.cashflow_price == null
    ? "现金流 ETF 报价待核验"
    : contribution.cashflow_shares > 0
      ? `现金流 ETF 预计买入 ${formatNumber(contribution.cashflow_shares, 0)} 份`
      : "现金流 ETF 本期资金不足一手，请累计至下期";
  const reviewNote = latestPlan?.review_status === "review"
    ? "今天为季度复核日，可按带宽复核卖出。"
    : latestPlan?.review_status === "outside_review"
      ? "当前不在季度复核日，只生成定投买入计划。"
      : "";
  return `
    <aside class="etf-plan-summary">
      <div class="section-head compact-head">
        <div>
          <h2>${modeLabel()}</h2>
        </div>
        <label class="etf-equity-from">
          <span>本期计划资金(元)</span>
          <input id="etf-cash" type="number" min="0" step="100" value="${escapeHtml(state.cashToInvest)}" />
        </label>
      </div>
      <p class="etf-scope-note">现金流ETF按${cashflowFrequencyLabel()}，本期资金按 HALO 与现金流 ETF 的 6:1 分配。现金流 ETF 不参与 HALO 调仓。</p>
      ${latestPlan ? `<p class="etf-scope-note">费用为模拟假设：佣金万 ${commissionBasis}、每笔最低 ${money(costRules?.min_fee)} 元，单边滑点千 ${slippageBasis}；已计入预计金额和剩余现金。非交易时间或报价过期时为历史报价预览，开盘后请核对价格和实际费用再执行。</p>` : ""}
      ${contribution ? `<p class="etf-scope-note">本期 HALO ${money(contribution.halo_cash)} 元 · 现金流 ETF ${money(contribution.cashflow_cash)} 元 · ${cashflowPlan}</p>` : ""}
      ${reviewNote ? `<p class="etf-scope-note">${reviewNote}</p>` : ""}
      ${warnings.length > 0 ? renderWarnings(warnings) : ""}
      <div class="etf-summary-grid">
        <span><small>执行前总偏离</small><strong>${pct(summary.before_total_abs_deviation)}</strong></span>
        <span><small>执行后总偏离</small><strong>${pct(summary.after_total_abs_deviation)}</strong></span>
        <span><small>改善幅度</small><strong>${pct(summary.improvement_total_abs_deviation)}</strong></span>
        <span><small>现金占比</small><strong>${pct(cash.cash_weight_after)}</strong></span>
        <span><small>换手金额</small><strong>${money(portfolio.turnover_amount)}</strong></span>
        <span><small>HALO 交易笔数</small><strong>${portfolio.trade_count == null ? "—" : formatNumber(portfolio.trade_count, 0)}</strong></span>
      </div>
    </aside>
  `;
}

function renderWarnings(warnings) {
  return `
    <ul class="etf-warning-list">
      ${warnings.map((w) => `<li>${escapeHtml(w.message)}</li>`).join("")}
    </ul>
  `;
}

function quoteForDefinition(item) {
  return quoteBySymbol().get(item.symbol) || null;
}

function renderEtfMiniCard(item, { featured = false } = {}) {
  const quote = quoteForDefinition(item);
  const saved = localPosition(item.symbol);
  const row = (latestPlan?.rows || []).find((entry) => entry.symbol === item.symbol);
  const price = currentPriceFor(item);
  const changePct = quote?.change_pct;
  const shares = Number(saved.shares || 0);
  const value = shares * price;
  const action = row?.action || "HOLD";
  return `
    <article class="etf-mini-card ${featured ? "is-featured" : ""}">
      <div class="etf-mini-head">
        <div>
          <p>${escapeHtml(item.code)} · ${escapeHtml(item.bucket)}</p>
          <h3>${escapeHtml(item.name)}</h3>
        </div>
        <span class="status-chip ${sideClass(action)}">${sideLabel(action)}</span>
      </div>
      <div class="etf-mini-price">
        <strong class="reading-number reading-number--price">${price ? money(price, 3) : "-"}</strong>
        <span class="${changePct == null ? "" : Number(changePct) >= 0 ? "etf-positive" : "etf-negative"}">
          ${changePct != null ? `${money(changePct)}%` : priceSourceLabel(item)}
        </span>
      </div>
      <div class="etf-mini-metrics">
        <span><small>HALO目标</small><b>${pct(row?.target_weight)}</b></span>
        <span><small>持仓</small><b>${formatNumber(shares, 0)}</b></span>
        <span><small>权益</small><b>${money(value)}</b></span>
        <span><small>成交额</small><b>${amountText(quote?.amount)}</b></span>
      </div>
    </article>
  `;
}

function renderCashflowMiniCard(item, { featured = false } = {}) {
  const quote = quoteForDefinition(item);
  const price = currentPriceFor(item);
  const changePct = quote?.change_pct;
  const shares = Number(localPosition(item.symbol).shares || 0);
  return `
    <article class="etf-mini-card etf-mini-card--cashflow ${featured ? "is-featured" : ""}">
      <div class="etf-mini-head">
        <div>
          <p>${escapeHtml(item.code)} · CASHFLOW</p>
          <h3>${escapeHtml(item.name)}</h3>
        </div>
        <span class="status-chip etf-cashflow-fixed">${cashflowFrequencyLabel()}</span>
      </div>
      <div class="etf-mini-price">
        <strong class="reading-number reading-number--price">${price ? money(price, 3) : "-"}</strong>
        <span class="${changePct == null ? "" : Number(changePct) >= 0 ? "etf-positive" : "etf-negative"}">
          ${changePct != null ? `${money(changePct)}%` : priceSourceLabel(item)}
        </span>
      </div>
      <div class="etf-mini-metrics">
        <span><small>持仓</small><b>${formatNumber(shares, 0)}</b></span>
        <span><small>权益</small><b>${price ? money(shares * price) : "-"}</b></span>
        <span><small>成交额</small><b>${amountText(quote?.amount)}</b></span>
        <span><small>更新时间</small><b>${escapeHtml(formatDateTime(quote?.quote_time))}</b></span>
      </div>
    </article>
  `;
}

function renderQuoteDeck() {
  const haloItems = HALO_ETFS;
  return `
    <section class="etf-top-deck">
      <div class="etf-mini-grid">
        ${renderCashflowMiniCard(CASHFLOW_ETF, { featured: true })}
        ${haloItems.map((item) => renderEtfMiniCard(item)).join("")}
      </div>
    </section>
  `;
}

function renderWorkbench() {
  return `
    <section class="etf-execution-table-card">
      <div class="section-head compact-head">
        <div>
          <h2>持仓与执行</h2>
        </div>
        <div class="etf-mode-inline">
          <button class="dropdown"
                  data-dropdown-id="etf-mode"
                  data-dropdown-size="compact"
                  type="button"
                  aria-haspopup="listbox"
                  aria-expanded="false">
            <span class="dropdown-icon" data-slot="icon" hidden></span>
            <span class="dropdown-label">${escapeHtml(modeLabel())}</span>
            <span class="dropdown-arrow" aria-hidden="true"><svg viewBox="0 0 10 10" width="11" height="11"><path d="M2 4l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
          </button>
        </div>
      </div>
      <div class="table-wrap compact-table-wrap">
        <table class="etf-dense-table etf-combined-table">
          <thead>
            <tr>
              <th>ETF</th>
              <th>份额</th>
              <th>成本价</th>
              <th>现价</th>
              <th>操作</th>
              <th>指令份额</th>
              <th>预计金额</th>
              <th>当前权重</th>
              <th>HALO目标权重</th>
              <th>执行后偏离</th>
            </tr>
          </thead>
          <tbody>${renderExecutionRows()}</tbody>
        </table>
      </div>
    </section>
  `;
}

function captureFocusedField() {
  const active = document.activeElement;
  if (!(active instanceof HTMLInputElement || active instanceof HTMLButtonElement)) return null;
  if (active.id === "etf-cash" || active.id === "etf-mode") {
    return { id: active.id, start: active.selectionStart, end: active.selectionEnd };
  }
  if (!active.dataset.symbol || !active.dataset.field) return null;
  return {
    symbol: active.dataset.symbol,
    field: active.dataset.field,
    start: active.selectionStart,
    end: active.selectionEnd,
  };
}

function restoreFocusedField(snapshot) {
  if (!snapshot) return;
  const selector = snapshot.id
    ? `#${snapshot.id}`
    : `[data-symbol="${CSS.escape(snapshot.symbol)}"][data-field="${CSS.escape(snapshot.field)}"]`;
  const next = document.querySelector(selector);
  if (!(next instanceof HTMLInputElement || next instanceof HTMLButtonElement)) return;
  next.focus({ preventScroll: true });
  try {
    if (snapshot.start != null && snapshot.end != null) next.setSelectionRange(snapshot.start, snapshot.end);
  } catch {
    // Numeric inputs do not always expose a text selection API.
  }
}

function renderAll(statusHtml = "") {
  const focused = captureFocusedField();
  document.getElementById("etf-overview").innerHTML = renderOverview();
  document.getElementById("etf-status").innerHTML = statusHtml;
  document.getElementById("etf-plan-summary").innerHTML = renderPlanSummary();
  const quoteAt = latestPayload?.updated_at || latestPayload?.generated_at || latestPayload?.data_timestamp;
  document.getElementById("etf-quote-clock").textContent = `${latestPayload?.cache_status === "stale" ? "旧行情 · " : ""}${quoteAt ? `行情更新 ${formatDateTime(quoteAt)}` : "行情观测时间未提供"}`;
  document.getElementById("etf-quote-deck").innerHTML = renderQuoteDeck();
  document.getElementById("etf-workbench").innerHTML = renderWorkbench();
  renderEquityCurve(equityCurveCache);
  const govEl = document.getElementById("etf-governance-content");
  if (govEl) govEl.innerHTML = renderGovernance();
  bindControls();
  applyEtfView();
  restoreFocusedField(focused);
}

function revealInitialEtfContent() {
  if (initialContentRevealPlayed) return;
  const root = document.getElementById("page-root");
  if (!root || !document.getElementById("etf-workbench")) return;
  // Quote and plan data land after the router has already revealed the shell.
  // Reveal only the newly-populated page sections; later refreshes, form edits
  // and strategy generation keep their local, interruptible transitions.
  revealStagger(root, {
    selector: ":scope > section:not(#etf-equity-curve)",
  });
  initialContentRevealPlayed = true;
}

function updateStateFromInput(target) {
  if (!(target instanceof HTMLInputElement || target instanceof HTMLButtonElement)) return false;
  if (target.id === "etf-mode") {
    state.mode = target.value === "monthly_dca_quarterly_rebalance" ? "monthly_dca_quarterly_rebalance" : "weekly_dca_quarterly_rebalance";
    return true;
  }
  if (target.id === "etf-cash") {
    state.cashToInvest = target.value && Number(target.value) >= 0 ? target.value : "0";
    return true;
  }
  const symbol = target.dataset.symbol;
  const field = target.dataset.field;
  if (!symbol || !field) return false;
  const current = { ...localPosition(symbol) };
  if (field === "shares") current.shares = Math.max(0, Math.floor(Number(target.value || 0)));
  if (field === "costPrice") current.costPrice = target.value && Number(target.value) >= 0 ? target.value : "0";
  state.positions = { ...state.positions, [symbol]: current };
  return true;
}

function applyEtfView() {
  document.getElementById("etf-quote-deck").hidden = etfView !== "overview";
  document.getElementById("etf-workbench").hidden = etfView !== "execution";
  document.querySelectorAll("[data-etf-view]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.etfView === etfView));
  });
}

function bindControls() {

  document.querySelectorAll("[data-etf-view]").forEach((button) => {
    button.onclick = () => { etfView = button.dataset.etfView; applyEtfView(); };
  });
  const modeRoot = document.querySelector('.dropdown[data-dropdown-id="etf-mode"]');
  if (modeRoot) {
    mountDropdown(modeRoot, {
      items: [
        { value: "weekly_dca_quarterly_rebalance", label: "周度定投+季度调仓" },
        { value: "monthly_dca_quarterly_rebalance", label: "月度定投+季度调仓" },
      ],
      value: state.mode,
      placeholder: "选择模式",
      onChange: (v) => {
        changeStrategyFrequency(v === "monthly_dca_quarterly_rebalance" ? "month" : "week");
      },
    });
  }
  document.getElementById("etf-cash")?.addEventListener("input", (event) => {
    if (updateStateFromInput(event.target)) handleStateChange();
  });
  document.querySelectorAll(".etf-cell-input").forEach((input) => {
    input.addEventListener("input", (event) => {
      if (updateStateFromInput(event.target)) handleStateChange();
    });
  });
}

function changeStrategyFrequency(value) {
  const frequency = value === "month" ? "month" : "week";
  if (equityCurveFrequency === frequency) return;
  equityCurveFrequency = frequency;
  state.mode = frequency === "month" ? "monthly_dca_quarterly_rebalance" : "weekly_dca_quarterly_rebalance";
  handleStateChange();
  if (equityCurveMode === "simulation") {
    // A curve calculated for the previous frequency must not remain visible
    // under the new selection while the fresh request is in flight.
    equityCurveController?.abort();
    equityCurveCache = null;
    equityCurveSignature = null;
    renderEquityCurve(null, equityCurveMode);
    void loadEquityCurve();
  }
}

function handleStateChange() {
  saveState();
  if (debounceTimer) window.clearTimeout(debounceTimer);
  debounceTimer = window.setTimeout(() => {
    void planRebalance();
    if (equityCurveMode === "holdings") void loadEquityCurve();
  }, 650);
  const status = document.getElementById("etf-status");
  if (status) status.innerHTML = statusBanner("正在更新执行计划", "loading");
}

function buildPlanPayload() {
  const cashflowQuote = quoteForDefinition(CASHFLOW_ETF);
  // A retained close can be used for a clearly labelled preview; it is not a
  // claim that the quote is executable or still current.
  const cashflowPrice = cashflowQuote?.last_price ?? cashflowQuote?.prev_close;
  return {
    // The backend verifies the actual exchange review date before selling.
    mode: "quarterly_rebalance",
    rebalance_offset_days: state.rebalanceOffsetDays,
    period_cash_to_invest: String(state.cashToInvest || 0),
    cashflow_price: cashflowPrice != null && Number(cashflowPrice) > 0 ? String(cashflowPrice) : undefined,
    lot_size: 100,
    tolerance_pct: 0.02,
    hard_tolerance_pct: 0.05,
    positions: HALO_ETFS.map((item) => {
      const saved = localPosition(item.symbol);
      const quote = quoteForDefinition(item);
      const price = quote?.last_price ?? quote?.prev_close;
      return {
        symbol: item.symbol,
        shares: Math.max(0, Math.floor(Number(saved.shares || 0))),
        cost_price: String(saved.costPrice || "0"),
        current_price: price != null && Number(price) > 0 ? String(price) : undefined,
      };
    }),
  };
}

async function planRebalance() {
  planController?.abort();
  planController = new AbortController();
  // 2026-08-15: dim #page-root before kicking off the re-plan. The new
  // renderAll() replaces four section innerHTMLs in a single tick; the
  // brief dim-out → fade-in makes position-input / mode-ddown
  // changes read as a continuous transition.
  try {
    latestPlan = await api.planEtfRebalance(buildPlanPayload(), { signal: planController.signal });
    // Success is the re-rendered plan itself — no confirmation banner. The
    // empty argument also clears the in-flight "正在更新执行计划" note.
    renderAll();
  } catch (error) {
    if (error?.name === "AbortError") return;
    latestPlan = null;
    renderAll(statusBanner(`执行计划暂不可用：${String(error?.message || error).slice(0, 90)}`, "warning"));
  }
}

function quoteMayUpdateLiveCurve(payload) {
  if (payload?.source_status !== "ok" || payload?.cache_status === "stale") return false;
  const now = new Date();
  const fields = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(now);
  const minutes = Number(fields.find((part) => part.type === "hour")?.value) * 60
    + Number(fields.find((part) => part.type === "minute")?.value);
  if (minutes < 570 || minutes >= 910) return false;
  const chinaDay = (value) => value.toLocaleDateString("en-CA", { timeZone: "Asia/Shanghai" });
  const today = chinaDay(now);
  const byCode = new Map(allQuotes(payload).map((item) => [item.code, item]));
  return QUOTE_ETFS.every((etf) => {
    const quote = byCode.get(etf.code);
    const time = quote?.quote_time ? new Date(quote.quote_time) : null;
    return quote?.status === "ok" && Number(quote.last_price) > 0 && time
      && !Number.isNaN(time.getTime()) && chinaDay(time) === today;
  });
}

async function loadQuotes({ force = false, automatic = false, quoteRetry = false, signal: outerSignal } = {}) {
  quotesReadPending = true;
  activeController?.abort();
  activeController = new AbortController();
  const signal = outerSignal ? AbortSignal.any([activeController.signal, outerSignal]) : activeController.signal;
  if (!automatic) renderAll(statusBanner(force ? "正在刷新行情" : "正在读取行情", "loading"));
  try {
    if (automatic) invalidateCache("/etf/quotes");
    const payload = force
      ? await api.refreshEtfQuotes("all", { signal })
      : await api.getEtfQuotes("all", { signal });
    if (signal.aborted) return;
    if (payload?.refresh_enqueued && quoteRefreshAttempts < 15) {
      quoteRefreshAttempts += 1;
      if (quoteRetryTimer) window.clearTimeout(quoteRetryTimer);
      quoteRetryTimer = window.setTimeout(() => {
        quoteRetryTimer = null;
        void loadQuotes({ automatic: true, quoteRetry: true });
      }, 2000);
    } else if (!payload?.refresh_enqueued) {
      if (quoteRetryTimer) window.clearTimeout(quoteRetryTimer);
      quoteRetryTimer = null;
      quoteRefreshAttempts = 0;
    }
    if (automatic && JSON.stringify(payload) === JSON.stringify(latestPayload)) {
      if (!quoteRetry || quoteMayUpdateLiveCurve(payload)) requestAutomaticEquityRefresh();
      return;
    }
    latestPayload = payload;
    await planRebalance();
    if (!signal.aborted && ((automatic && !quoteRetry) || quoteMayUpdateLiveCurve(payload))) {
      requestAutomaticEquityRefresh();
    }
  } catch (error) {
    if (error?.name === "AbortError") return;
    renderAll(statusBanner("行情读取失败；将保留最新可用收盘价生成计划。", "warning"));
    return false;
  } finally { quotesReadPending = false; }
  revealInitialEtfContent();
}

export async function renderAshareEtf() {
  etfView = "overview";
  initialContentRevealPlayed = false;
  initialEquityRevealPlayed = false;
  renderShell();
  renderAll(statusBanner("正在读取 A股ETF 行情", "loading"));
  const loadPromise = loadQuotes().catch((error) => {
    console.error("ashare-etf:initial-load:error", error);
  });
  // Equity curve loads in parallel — never blocks initial paint of the
  // overview / quote deck / workbench.
  void loadEquityCurve();
  const automatic = mountAutomaticRead(({signal}) => loadQuotes({signal, automatic: true}), {intervalMs: 300000, isBusy: () => quotesReadPending || Boolean(document.activeElement?.closest("input,textarea"))});
  return {
    // The shell is already mounted above. Expose the request as readiness
    // metadata instead of a blocking mount step so a rapid SPA navigation
    // cannot race an in-flight ETF quote request against the next page.
    ready: loadPromise,
    async unmount() {
      automatic.stop();
      activeController?.abort();
      planController?.abort();
      equityCurveController?.abort();
      activeController = null;
      planController = null;
      equityCurveController = null;
      equityReadPending = false;
      equityRefreshQueued = false;
      equityHistoryTrackingSignal = null;
      if (debounceTimer) window.clearTimeout(debounceTimer);
      if (quoteRetryTimer) window.clearTimeout(quoteRetryTimer);
      quoteRetryTimer = null;
      quoteRefreshAttempts = 0;
      destroyChartsForPage("ashare-etf-equity-");
      void loadPromise.catch(() => null);
    },
    async pause() { automatic.pause(); },
    async resume() { automatic.resume(); },
  };
}

export const renderPage = renderAshareEtf;
