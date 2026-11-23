// P1-STATE-001: the shell health footer must reflect observable state, never
// a static optimistic default (INV-004). Two SEPARATE concepts live here:
//
//   service health — from GET /health (application + database readiness);
//   data quality   — from the outcome of actual /api/v1 data requests
//                    (tracked by core/api.js), NOT from /health, which cannot
//                    know whether market data sources are degraded.
//
// Both chips start as "unknown" and only turn positive on evidence. A failed
// health request shows 服务不可达 / keeps the last known data state honest;
// a green dot without evidence is a bug, not a default.

const SERVICE_LABELS = {
  ready: "服务正常",
  degraded: "服务降级",
  unreachable: "服务不可达",
  unknown: "服务状态未知",
};

const DATA_LABELS = {
  ok: "数据正常",
  stale: "数据已过期",
  degraded: "部分数据降级",
  unknown: "数据状态未知",
};

const POLL_INTERVAL_MS = 45000;

export function serviceLabels() {
  return { ...SERVICE_LABELS };
}

export function dataLabels() {
  return { ...DATA_LABELS };
}

export function deriveServiceState(payload, error) {
  if (error) return "unreachable";
  const status = String((payload || {}).status || "").toLowerCase();
  if (status === "ready") return "ready";
  if (status === "degraded") return "degraded";
  return "unknown";
}

/**
 * 页面级数据陈旧声明（2026-11-19，ACCEPTANCE §1）。
 *
 * 页脚的数据状态此前只看「请求是否有过成功」：只要 HTTP 通了就显示「数据正常」。
 * 但交易工作区可能返回 200 而归档最后一根 K 线已经滞后数周（载荷里
 * ``freshness.state = "stale"`` + ``candle_stale`` 缺口）。那种情况下顶栏说
 * 「行情已过期」、页脚说「数据正常」，正是验收明确一票否决的自相矛盾。
 *
 * 页面在拿到载荷后调用本函数声明自己看到的数据新鲜度；ceiling 按严重度单调
 * 上调（ok < degraded < stale），不会因为后续某个请求成功就跳回正常。传 null
 * 清除声明（例如离开该页）。
 */
const DATA_STATE_SEVERITY = { ok: 0, degraded: 1, stale: 2 };

let dataStateCeiling = null;
let renderDataChipExternal = null;

/**
 * 把来源方的新鲜度词汇归一化为页脚三态。
 *
 * 工作区 API 的 ``freshness.state`` 用 ``fresh / stale / unknown / due / missing``
 * （见 ``app/api/v1/endpoints/trading_workspace.py`` 的 ``FRESHNESS_*``），而页脚
 * 只有 ok / degraded / stale。此前直接透传，于是 ``"fresh"`` 落进「非三态」分支
 * 被当成清除指令，页面明明就绪、页脚却回落到「数据状态未知」。
 *
 * 映射口径：fresh → ok；stale → stale；missing（无已闭合 K 线）与 due（新收盘
 * 未入账）→ degraded；unknown 与其它未知词汇 → null（不声明，交给请求结果判定，
 * 不冒充正常）。
 */
export function normalizePageDataState(state) {
  if (state === "ok" || state === "fresh") return "ok";
  if (state === "stale") return "stale";
  if (state === "degraded" || state === "missing" || state === "due") return "degraded";
  return null;
}

export function declarePageDataState(state) {
  const next = normalizePageDataState(state);
  if (next === null) {
    dataStateCeiling = null;
  } else if (
    dataStateCeiling === null ||
    DATA_STATE_SEVERITY[next] > DATA_STATE_SEVERITY[dataStateCeiling]
  ) {
    // 严重度只升不降：ok 不能压住后来的 degraded/stale，stale 一经声明即保持。
    dataStateCeiling = next;
  }
  if (renderDataChipExternal) renderDataChipExternal();
}

export function deriveDataState(tracker) {
  if (!tracker) return dataStateCeiling || "unknown";
  if (dataStateCeiling === "stale") return "stale";
  if (tracker.lastFailureAt > tracker.lastSuccessAt) return "degraded";
  if (tracker.successCount > 0) return dataStateCeiling || "ok";
  return dataStateCeiling || "unknown";
}

let started = false;
let dataTracker = null;
// Set by startShellHealth once the chip DOM is bound; lets the module-level
// tracker registration refresh an already-mounted footer.
let renderDataChip = null;

/** main.js wires core/api.js's tracker here once; the data chip then renders
 * from real request outcomes on every refresh cycle. */
export function registerDataQualityTracker(tracker) {
  dataTracker = tracker;
  if (renderDataChip) renderDataChip();
}

export function startShellHealth({
  documentRef = typeof document === "undefined" ? null : document,
  fetchImpl = typeof fetch === "undefined" ? null : fetch,
  intervalMs = POLL_INTERVAL_MS,
} = {}) {
  if (started || !documentRef || !fetchImpl) return null;
  started = true;

  const dots = {
    service: documentRef.querySelector('[data-shell-health-dot="service"]'),
    data: documentRef.querySelector('[data-shell-health-dot="data"]'),
  };
  const labels = {
    service: documentRef.querySelector('[data-shell-health-label="service"]'),
    data: documentRef.querySelector('[data-shell-health-label="data"]'),
  };

  const render = (kind, state, labelMap) => {
    const dot = dots[kind];
    const label = labels[kind];
    if (dot) dot.dataset.state = state;
    if (label) label.textContent = labelMap[state] || labelMap.unknown;
  };

  function refreshDataChip() {
    render("data", deriveDataState(dataTracker), DATA_LABELS);
  }
  renderDataChip = refreshDataChip;
  // 页面级陈旧声明也要能刷新已挂载的页脚。
  renderDataChipExternal = refreshDataChip;

  const pollService = async () => {
    let payload = null;
    let error = null;
    try {
      const response = await fetchImpl("/health", { cache: "no-store" });
      payload = response.ok ? await response.json() : null;
      if (!response.ok) error = new Error(`health_${response.status}`);
    } catch (err) {
      error = err;
    }
    render("service", deriveServiceState(payload, error), SERVICE_LABELS);
    refreshDataChip();
  };

  render("service", "unknown", SERVICE_LABELS);
  render("data", "unknown", DATA_LABELS);

  void pollService();
  // Early settle refresh: initial page data requests usually finish within a
  // few seconds; the regular 45 s cadence stays low-frequency as specified.
  const earlyRefresh = setTimeout(refreshDataChip, 4000);
  const timer = setInterval(pollService, intervalMs);
  return {
    stop: () => {
      clearTimeout(earlyRefresh);
      clearInterval(timer);
    },
    pollService,
    refreshDataChip,
  };
}
