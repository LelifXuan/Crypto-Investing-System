const API_PREFIX = "/api/v1";
const cacheStore = new Map();
const inflightStore = new Map();
const requestVersions = new Map();
let requestRevision = 0;

const DEFAULT_GET_TIMEOUT_MS = 12000;
const DEFAULT_POST_TIMEOUT_MS = 20000;
// I2 超时对齐（tech-debt-backlog I2）：宏观同步 POST 曾用默认 20s 超时，而
// 服务端整批有界超时为 macro_sync_batch_timeout_seconds（默认 180s）——客户端
// 会在服务端正常收尾前误报超时。现在客户端等待覆盖服务端整批上限（180s + 10s
// 传输余量）；AbortSignal 仍即时取消（可取消），失败/超时时服务端保留旧快照并
// 返回 503（保旧快照）。tests/test_macro_sync_pipeline.py 静态钉住该对齐关系。
const MACRO_SYNC_POST_TIMEOUT_MS = 190000;
const STRATEGY_CLIENT_TTL_SECONDS = {
  "15m": 30,
  "1h": 60,
  "4h": 180,
  "1d": 300,
  "1w": 900,
  "30d": 1800,
  "1M": 1800,
};

function buildUrl(path, params = {}) {
  const url = new URL(`${window.location.origin}${API_PREFIX}${path}`);
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") {
      url.searchParams.set(key, String(value));
    }
  });
  return url.toString();
}

function sleep(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

function shouldRetry(method, retry) {
  return method === "GET" && Number(retry || 0) > 0;
}

function composeAbortSignal(signal, timeoutMs) {
  const controller = new AbortController();
  let timer = null;

  const abortFromParent = () => {
    controller.abort(signal?.reason || new DOMException("Aborted", "AbortError"));
  };

  if (signal) {
    if (signal.aborted) {
      abortFromParent();
    } else {
      signal.addEventListener("abort", abortFromParent, { once: true });
    }
  }

  if (timeoutMs > 0) {
    timer = window.setTimeout(() => {
      controller.abort(new DOMException("Request timeout", "TimeoutError"));
    }, timeoutMs);
  }

  return {
    signal: controller.signal,
    cleanup() {
      if (timer) window.clearTimeout(timer);
      if (signal) signal.removeEventListener("abort", abortFromParent);
    },
  };
}

function isAbortLikeError(error) {
  return error?.name === "AbortError" || error?.name === "TimeoutError";
}

// P1-STATE-001: observable data-quality evidence for the shell health chips.
// Counts final request outcomes (cache hits included — they are proof of a
// past successful response). Health endpoints are excluded: service health
// and market-data quality must stay separate concepts.
export const dataQualityTracker = {
  successCount: 0,
  failureCount: 0,
  lastSuccessAt: 0,
  lastFailureAt: 0,
};

function isHealthRequest(url) {
  return url.split("?")[0].endsWith("/health") || url.includes("/health/");
}

export async function requestJson(
  path,
  {
    method = "GET",
    params = {},
    body,
    ttl = 0,
    force = false,
    signal,
    timeoutMs,
    retry = 0,
    retryDelayMs = 250,
  } = {},
) {
  const url = buildUrl(path, params);
  const cacheKey = `${method}:${url}:${body ? JSON.stringify(body) : ""}`;
  const now = Date.now();
  if (!force && ttl > 0) {
    const cached = cacheStore.get(cacheKey);
    if (cached && cached.expiresAt > now) {
      return cached.value;
    }
  }
  if (!force && !signal && inflightStore.has(cacheKey)) {
    return inflightStore.get(cacheKey);
  }
  const revision = ++requestRevision;
  requestVersions.set(cacheKey, revision);
  const request = (async () => {
    let attempt = 0;
    const maxAttempts = shouldRetry(method, retry) ? Number(retry) + 1 : 1;
    while (attempt < maxAttempts) {
      const timeout = timeoutMs ?? (method === "GET" ? DEFAULT_GET_TIMEOUT_MS : DEFAULT_POST_TIMEOUT_MS);
      const composed = composeAbortSignal(signal, timeout);
      try {
        const response = await fetch(url, {
          method,
          headers: body ? { "Content-Type": "application/json" } : undefined,
          body: body ? JSON.stringify(body) : undefined,
          signal: composed.signal,
        });
        if (!response.ok) {
          const text = await response.text();
          throw new Error(text || `${response.status}`);
        }
        const data = await response.json();
        if (composed.signal.aborted) throw composed.signal.reason;
        // Invalidated or superseded requests may finish for their original
        // caller, but must never republish stale data into the shared cache.
        if (ttl > 0 && requestVersions.get(cacheKey) === revision) {
          cacheStore.set(cacheKey, { value: data, expiresAt: Date.now() + ttl * 1000 });
        }
        return data;
      } catch (error) {
        if (isAbortLikeError(error) || attempt >= maxAttempts - 1) {
          throw error;
        }
        await sleep(retryDelayMs * (attempt + 1));
      } finally {
        composed.cleanup();
      }
      attempt += 1;
    }
    throw new Error("request_failed");
  })().finally(() => {
    if (inflightStore.get(cacheKey) === tracked) inflightStore.delete(cacheKey);
    if (ttl <= 0 && requestVersions.get(cacheKey) === revision) requestVersions.delete(cacheKey);
  });
  const tracked = request.then(
    (value) => {
      if (!isHealthRequest(url)) {
        dataQualityTracker.successCount += 1;
        dataQualityTracker.lastSuccessAt = Date.now();
      }
      return value;
    },
    (error) => {
      if (!isHealthRequest(url) && !isAbortLikeError(error)) {
        dataQualityTracker.failureCount += 1;
        dataQualityTracker.lastFailureAt = Date.now();
      }
      throw error;
    },
  );
  if (!signal) {
    inflightStore.set(cacheKey, tracked);
  }
  return tracked;
}

export function invalidateCache(prefix = "") {
  [...new Set([...cacheStore.keys(), ...requestVersions.keys()])].forEach((key) => {
    if (!prefix || key.includes(prefix)) {
      cacheStore.delete(key);
      requestVersions.set(key, ++requestRevision);
      inflightStore.delete(key);
    }
  });
}

export const api = {
  precomputeHint(payload, options = {}) {
    return requestJson("/precompute/hint", {
      method: "POST",
      body: payload,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 10000,
    });
  },
  getPrecomputeStatus() {
    return requestJson("/precompute/status", { ttl: 3, retry: 1 });
  },
  getTaskStatus(taskKey, options = {}) {
    return requestJson(`/precompute/tasks/${encodeURIComponent(taskKey)}`, {
      params: { wait_ms: options.waitMs },
      ttl: options.waitMs ? 0 : 2,
      retry: 1,
      force: options.force ?? false,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 10000,
    });
  },
  getEtfCatalog(options = {}) {
    return requestJson("/etf/catalog", {
      ttl: 60,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  getAshareEtfQuotes(group = "all", options = {}) {
    return requestJson("/ashare-etf/quotes", {
      params: { group, force: options.force ? "true" : "false" },
      ttl: options.force ? 0 : 10,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  getEtfQuotes(group = "all", options = {}) {
    return requestJson("/etf/quotes", {
      params: { group, force: options.force ? "true" : "false" },
      ttl: options.force ? 0 : 10,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  refreshEtfQuotes(group = "all", options = {}) {
    invalidateCache("/etf/quotes");
    invalidateCache("/ashare-etf/quotes");
    return requestJson("/etf/quotes/refresh", {
      method: "POST",
      params: { group },
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
    });
  },
  planEtfRebalance(payload, options = {}) {
    return requestJson("/ashare-etf/rebalance/plan", {
      method: "POST",
      body: payload,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
    });
  },
  getEtfEquityCurve(payload, options = {}) {
    return requestJson("/ashare-etf/equity-curve", {
      method: "POST",
      body: payload,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 15000,
    });
  },
  getEtfSimulation(payload, options = {}) {
    return requestJson("/ashare-etf/simulation", {
      method: "POST",
      body: payload,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 30000,
    });
  },
  getGoldAllocation(options = {}) {
    return requestJson("/gold/allocation", {
      ttl: options.force ? 0 : 30,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  getGoldFundamentals(options = {}) {
    return requestJson("/gold/fundamentals", {
      ttl: options.force ? 0 : 300,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  getGoldMarketState(options = {}) {
    return requestJson("/gold/market-state", {
      params: { force: options.force ? "true" : "false" },
      ttl: options.force ? 0 : 30,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  planGoldAllocation(payload, options = {}) {
    return requestJson("/gold/allocation/plan", {
      method: "POST",
      body: payload,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
    });
  },
  planGoldExecution(payload, options = {}) {
    return requestJson("/gold/execution-plan", {
      method: "POST",
      body: payload,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
    });
  },

  // ── Gold V3 ──

  getGoldV3Allocation(options = {}) {
    return requestJson("/gold/v3/allocation", {
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 10000,
    });
  },

  getGoldDerivatives(options = {}) {
    return requestJson("/gold/derivatives", {
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 10000,
    });
  },

  // ── Gold Workbench (V5 page aggregation) ──

  // The gold-allocation page (gold_v5.js) consumes one workbench payload
  // instead of fanning out to /gold/v3/allocation + /gold/market-state +
  // /gold/derivatives. chart_series_or_chart_token.path points to
  // /gold/workbench/charts/{snapshot_id} for the candle series bound to
  // this snapshot.
  getGoldWorkbench(options = {}) {
    return requestJson("/gold/workbench", {
      ttl: options.force ? 0 : 8,
      force: options.force ?? false,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 8000,
    });
  },

  getGoldWorkbenchCharts(snapshotId, options = {}) {
    return requestJson(`/gold/workbench/charts/${encodeURIComponent(snapshotId)}`, {
      ttl: options.force ? 0 : 8,
      force: options.force ?? false,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 5000,
    });
  },

  saveGoldPolicy(payload, options = {}) {
    invalidateCache("/gold/workbench");
    return requestJson("/gold/policy", {
      method: "POST",
      body: payload,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
    });
  },

  getBtcDerivativesDashboard(query = {}, options = {}) {
    return requestJson("/btc-derivatives/dashboard", {
      params: {
        expiry: query.selectedExpiry || "",
        expiry_mode: query.expiryMode || "constant_maturity",
        maturity_bucket: query.maturityBucket || "60D",
        window: query.window || "",
        strike_range_pct: query.strikeRangePct || "30",
      },
      ttl: options.force ? 0 : 20,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  refreshBtcDerivativesDashboard(query = {}, options = {}) {
    invalidateCache("/btc-derivatives/dashboard");
    return requestJson("/btc-derivatives/dashboard/refresh", {
      method: "POST",
      params: {
        expiry: query.selectedExpiry || "",
        expiry_mode: query.expiryMode || "constant_maturity",
        maturity_bucket: query.maturityBucket || "60D",
        window: query.window || "",
        strike_range_pct: query.strikeRangePct || "30",
      },
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
    });
  },
  getRefreshJob(jobId, options = {}) {
    return requestJson(`/refresh-jobs/${jobId}`, {
      ttl: 0,
      force: true,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 5000,
    });
  },
  getBtcDerivativesSourceStatus(options = {}) {
    return requestJson("/btc-derivatives/sources/status", {
      ttl: 5,
      force: options.force ?? false,
      signal: options.signal,
    });
  },
  probeBtcDerivativesSources(options = {}) {
    invalidateCache("/btc-derivatives/sources/status");
    return requestJson("/btc-derivatives/sources/probe", {
      method: "POST",
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 45000,
    });
  },
  getBtcDerivativesLiveSnapshot(query = {}, options = {}) {
    return requestJson("/btc-derivatives/live/snapshot", {
      params: {
        expiry: query.selectedExpiry || "",
        expiry_mode: query.expiryMode || "constant_maturity",
        maturity_bucket: query.maturityBucket || "60D",
        window: query.window || "",
        strike_range_pct: query.strikeRangePct || "30",
      },
      ttl: options.force ? 0 : 20,
      force: options.force ?? false,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 45000,
    });
  },
  refreshBtcDerivativesLiveSnapshot(query = {}, options = {}) {
    invalidateCache("/btc-derivatives/dashboard");
    invalidateCache("/btc-derivatives/live/snapshot");
    return requestJson("/btc-derivatives/live/refresh", {
      method: "POST",
      params: {
        expiry: query.selectedExpiry || "",
        expiry_mode: query.expiryMode || "constant_maturity",
        maturity_bucket: query.maturityBucket || "60D",
        window: query.window || "",
        strike_range_pct: query.strikeRangePct || "30",
      },
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 45000,
    });
  },
  planBtcDerivativeHedge(payload, options = {}) {
    return requestJson("/btc-derivatives/hedge-plan", {
      method: "POST",
      body: payload,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
    });
  },
  getAnalysisBundle(instrumentId, timeframe, viewWindow = "default", options = {}) {
    return requestJson("/analysis/bundle", {
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
        view_window: viewWindow,
      },
      ttl: 20,
      force: options.force ?? false,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 30000,
      retry: 1,
    });
  },
  refreshAnalysisBundle(instrumentId, timeframe, viewWindow = "default", options = {}) {
    invalidateCache("/analysis/bundle");
    return requestJson("/analysis/refresh", {
      method: "POST",
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
        view_window: viewWindow,
      },
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 30000,
    });
  },
  getLatestQuote(instrumentId, options = {}) {
    return requestJson("/market-prices/quotes/latest", {
      params: { instrument_id: instrumentId, prefer_live: options.preferLive ? "true" : "false", wait_ms: options.waitMs },
      ttl: 0, force: true, signal: options.signal, timeoutMs: options.timeoutMs ?? 8000,
    });
  },
  getLatestMark(instrumentId, options = {}) {
    return requestJson("/market-prices/marks/latest", {
      params: {
        instrument_id: instrumentId,
        prefer_live: options.preferLive ? "true" : "false",
        persist_live: options.persistLive === false ? "false" : "true",
      },
        ttl: 300,
        force: options.force ?? false,
        signal: options.signal,
        timeoutMs: options.timeoutMs ?? 5000,
      });
  },
  getCandles(instrumentId, timeframe, limit, options = {}) {
    return requestJson("/marketdata/candles", {
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
        limit,
        prefer_live: options.preferLive ? "true" : "false",
      },
      ttl: 20,
      force: options.force ?? false,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
      retry: 1,
    });
  },
  getMarketEvents(limit = 60, translate = false, options = {}) {
    return requestJson("/marketevents", {
      params: { limit, translate },
      ttl: translate ? 5 : 30,
      retry: 1,
      force: options.force ?? false,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 5000,
    });
  },
  getSupplyEventCalendar(options = {}) {
    return requestJson("/market-events/supply-event-calendar", {
      params: { limit: options.limit ?? 100 },
      ttl: options.ttl ?? 60,
      force: options.force ?? false,
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 5000,
    });
  },
  syncMarketEvents(options = {}) {
    return requestJson("/market-events/sync", { method: "POST", signal: options.signal });
  },
  getMarketEventTranslationStatus(options = {}) {
    return requestJson("/market-events/translations/status", { ttl: 3, force: true, signal: options.signal });
  },
  refreshMarketEventTranslations(options = {}) {
    return requestJson("/market-events/translations/refresh", {
      method: "POST",
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 35000,
      params: {
        limit: options.limit ?? 50,
        max_batches: options.maxBatches ?? 5,
        force: options.force ? "true" : "false",
      },
      force: true,
    });
  },
    getMacroOverview(options = {}) {
      return requestJson("/monitoring/macro-overview", {
        ttl: options.force ? 0 : 60,
        retry: 1,
        force: options.force ?? false,
        signal: options.signal,
        timeoutMs: options.timeoutMs,
      });
  },
  getMonitoringDashboard(instrumentId, timeframe, options = {}) {
    return requestJson("/monitoring/dashboard", {
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
      },
        ttl: 20,
        force: options.force ?? false,
        signal: options.signal,
        timeoutMs: options.timeoutMs,
        retry: 1,
      });
  },
  refreshMonitoringDashboard(instrumentId, timeframe, options = {}) {
    invalidateCache("/monitoring/dashboard");
    return requestJson("/monitoring/dashboard/refresh", {
      method: "POST",
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
      },
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 30000,
    });
  },
  getObservations(params) {
    return requestJson("/indicators/observations", { params, ttl: 30 });
  },
  refreshTechnical(instrumentId = "btc-usdt-perp", timeframe = "1h", options = {}) {
    invalidateCache("/indicators/observations");
    invalidateCache("/analysis/bundle");
    invalidateCache("/alerts/bundle");
    invalidateCache("/monitoring/dashboard");
    return requestJson("/indicators/refresh", {
      method: "POST",
      body: {
        instrument_id: instrumentId,
        timeframe,
        source_preference: options.sourcePreference || "gateio",
        fetch_limit: options.fetchLimit || 300,
        persist_candles: options.persistCandles ?? true,
        price_kind: options.priceKind || "last",
      },
    });
  },
  refreshMonitoringTechnical(instrumentId = "btc-usdt-perp", timeframe = "1h") {
    invalidateCache("/indicators/observations");
    invalidateCache("/monitoring/dashboard");
    return requestJson("/indicators/backfill", {
      method: "POST",
      params: { instrument_id: instrumentId, timeframe },
    });
  },
    refreshMacro(options = {}) {
      invalidateCache("/macro");
      invalidateCache("/monitoring/macro-overview");
      invalidateCache("/monitoring/dashboard");
      invalidateCache("monitoring:macro_overview");
      invalidateCache("monitoring_dashboard");
      return requestJson("/macro/sync", {
        method: "POST",
        signal: options.signal,
        timeoutMs: options.timeoutMs ?? MACRO_SYNC_POST_TIMEOUT_MS,
      });
    },
  refreshOnchain() {
    invalidateCache("monitoring:observations");
    return requestJson("/onchain/sync", { method: "POST" });
  },
  getMacroCalendar(limit = 200, options = {}) {
    // 宏观日历是计划性事件（未来日程），5 分钟内数据不会变化
    return requestJson("/macro/calendar", { params: { limit }, ttl: 300, signal: options.signal });
  },
  getAlertEvents(limit = 100) {
    return requestJson("/alerts/events", { params: { limit }, ttl: 20 });
  },
  getDivergenceSummary(instrumentId, timeframe, limit = 220) {
    return requestJson("/alerts/divergence", {
      params: { instrument_id: instrumentId, timeframe, limit },
      ttl: 20,
    });
  },
  getAlertsBundle(instrumentId, timeframe, options = {}) {
    return requestJson("/alerts/bundle", {
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
      },
      ttl: 20,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  refreshAlertsBundle(instrumentId, timeframe, options = {}) {
    invalidateCache("/alerts/bundle");
    return requestJson("/alerts/refresh", {
      method: "POST",
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
      },
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 30000,
    });
  },
  getMarketContext(instrumentId, timeframe, options = {}) {
    return requestJson("/market-context/snapshot", {
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
        cache_only: options.cacheOnly ?? true,
      },
      ttl: options.force ? 0 : 20,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  updateAlertEventStatus(alertEventId, status) {
    invalidateCache("/alerts/events");
    return requestJson(`/alerts/events/${encodeURIComponent(alertEventId)}/status`, {
      method: "PATCH",
      body: { status },
    });
  },
  getStructureSnapshot(instrumentId, timeframe, options = {}) {
    return requestJson("/structure/tab/snapshot", {
      params: {
        instrument_id: instrumentId,
        timeframe,
        include_geometry: options.includeGeometry ?? true,
        include_diagnostics: options.includeDiagnostics ?? false,
      },
      ttl: 20,
    });
  },
  getStructureBundle(instrumentId, timeframe, options = {}) {
    return requestJson("/structure/tab/bundle", {
      params: {
        instrument_id: instrumentId,
        timeframe,
        include_geometry: options.includeGeometry ?? true,
        candles_limit: options.candlesLimit ?? 220,
      },
      ttl: 20,
      force: options.force ?? false,
      signal: options.signal,
      retry: 1,
    });
  },
  getStructureEvents(instrumentId, timeframe, limit = 80) {
    return requestJson("/structure/tab/events", {
      params: { instrument_id: instrumentId, timeframe, limit },
      ttl: 15,
    });
  },
  getStructureAlerts(instrumentId, timeframe, limit = 80) {
    return requestJson("/structure/tab/alerts", {
      params: { instrument_id: instrumentId, timeframe, limit },
      ttl: 15,
    });
  },
  getStructureDiagnostics(instrumentId, timeframe) {
    return requestJson("/structure/tab/diagnostics", {
      params: { instrument_id: instrumentId, timeframe },
      ttl: 20,
      retry: 1,
    });
  },
  refreshStructure(instrumentId, timeframe, options = {}) {
    invalidateCache("/analysis/bundle");
    invalidateCache("/alerts/bundle");
    invalidateCache("/monitoring/dashboard");
    invalidateCache("/structure/tab/");
    invalidateCache("/marketdata/candles");
    invalidateCache("/market-prices/marks/latest");
    return requestJson("/structure/tab/refresh", {
      method: "POST",
      params: { instrument_id: instrumentId, timeframe },
      signal: options.signal,
    });
  },
  getStrategyBundle(instrumentId, timeframe, options = {}) {
    const normalizedTimeframe = timeframe === "1M" ? "30d" : timeframe;
    return requestJson("/strategy/bundle", {
      params: {
        instrument_id: instrumentId,
        timeframe: normalizedTimeframe,
      },
      ttl: STRATEGY_CLIENT_TTL_SECONDS[normalizedTimeframe] || 300,
      force: options.force ?? false,
      timeoutMs: options.timeoutMs ?? 12000,
      signal: options.signal,
      retry: 1,
    });
  },
  getUnifiedStrategy(instrumentId, options = {}) {
    const backendForce = options.forceBuild ?? options.force ?? false;
    return requestJson("/strategy/unified", {
      params: {
        instrument_id: instrumentId,
        force: backendForce ? "true" : "false",
      },
      ttl: backendForce || options.bypassCache ? 0 : 30,
      force: options.bypassCache ?? options.force ?? false,
      timeoutMs: options.timeoutMs ?? 15000,
      signal: options.signal,
      retry: 1,
    });
  },
  getStrategyScan(options = {}) {
    return requestJson("/strategy/scan", {
      params: options.force ? { force: true } : {},
      ttl: 0,
      force: true,
      timeoutMs: options.timeoutMs ?? 30000,
      signal: options.signal,
      retry: 1,
    });
  },
  prewarmStrategy(instrumentId, options = {}) {
    return requestJson("/strategy/prewarm", {
      method: "POST",
      params: { instrument_id: instrumentId },
      ttl: 0,
      force: true,
      timeoutMs: options.timeoutMs ?? 3000,
      signal: options.signal,
      retry: 0,
    });
  },
  refreshStrategyBundle(instrumentId, timeframe, options = {}) {
    const normalizedTimeframe = timeframe === "1M" ? "30d" : timeframe;
    invalidateCache("/strategy/bundle");
    return requestJson("/strategy/refresh", {
      method: "POST",
      params: {
        instrument_id: instrumentId,
        timeframe: normalizedTimeframe,
      },
      signal: options.signal,
      timeoutMs: options.timeoutMs ?? 12000,
    });
  },
  saveStrategySnapshot(instrumentId, timeframe) {
    invalidateCache("/strategy/");
    return requestJson("/strategy/signals", {
      method: "POST",
      body: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
        position: { side: "flat" },
      },
    });
  },
  getStrategyReview(instrumentId, timeframe, options = {}) {
    return requestJson("/strategy/review", {
      params: {
        instrument_id: instrumentId,
        timeframe: timeframe === "1M" ? "30d" : timeframe,
      },
      ttl: 20,
      signal: options.signal,
      retry: 1,
    });
  },
  seedDemo() {
    return requestJson("/bootstrap/seed", { method: "POST" });
  },
};
