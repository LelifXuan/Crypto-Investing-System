import { api } from "./api.js";

function abortError() {
  return new DOMException("The operation was aborted", "AbortError");
}

// PERF-R4: hint 风暴治理。冷启动时 schedulePageWarmup 的 5×4 网格曾背靠背
// 连发 20 个 /precompute/hint（实测 0–14ms 一个），与真正的数据请求抢事件循环。
// 两条规则：同一组合在 TTL 窗口内只发一次（会话级去重）；网格任务之间留间隔。
const HINT_DEDUPE_TTL_MS = 60_000;
const HINT_JOB_SPACING_MS = 250;
const hintFiredAt = new Map();

function shouldFireHint(key) {
  const now = Date.now();
  const last = hintFiredAt.get(key);
  if (last !== undefined && now - last < HINT_DEDUPE_TTL_MS) return false;
  hintFiredAt.set(key, now);
  return true;
}

function hintKey(parts) {
  return parts.map((part) => String(part ?? "")).join("|");
}

export function waitForAbortableDelay(ms, signal) {
  if (signal?.aborted) return Promise.reject(abortError());
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    function onAbort() {
      window.clearTimeout(timer);
      reject(abortError());
    }
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Wait for a tracked precompute task without leaving timers behind when the
 * SPA page is unmounted. A completed task still requires the caller to
 * re-read and verify the published snapshot; an unknown task is not success.
 */
export async function waitForPrecomputeTask(taskKey, options = {}) {
  if (!taskKey) return { status: "untracked" };
  const signal = options.signal;
  const intervalMs = options.intervalMs ?? 1000;
  const maxAttempts = options.maxAttempts ?? 90;
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    if (signal?.aborted) throw abortError();
    const status = await api.getTaskStatus(taskKey, {
      force: true,
      signal,
      timeoutMs: options.timeoutMs ?? 10000,
    });
    if (status?.status === "error") {
      throw new Error(status.last_error || "后台数据任务失败");
    }
    if (status?.status === "completed") return status;
    if (status?.status === "missing") throw new Error("后台任务状态不可用，请重试");
    // Evidence can arrive before the expensive decision is published. Keep
    // progress reads within the same abort scope as task polling.
    await options.onProgress?.(status, attempt);
    await waitForAbortableDelay(intervalMs, signal);
  }
  throw new Error("后台数据任务等待超时");
}

export function scheduleIdlePrecompute(options = {}) {
  const page = options.page ?? options.current_page;
  const instrumentId = options.instrumentId ?? options.instrument_id;
  const timeframe = options.timeframe;
  const viewWindow = options.viewWindow ?? options.view_window ?? "default";
  const visible = options.visible ?? true;
  const candidates = options.candidates ?? [];
  const reason = options.reason ?? "idle_after_first_paint";
  const priority = options.priority ?? 5;
  if (!page || !instrumentId || !timeframe) {
    return Promise.resolve();
  }
  const run = () => {
    if (!shouldFireHint(hintKey([page, instrumentId, timeframe, viewWindow, reason]))) {
      return Promise.resolve();
    }
    return api.precomputeHint({
      current_page: page,
      instrument_id: instrumentId,
      timeframe,
      view_window: viewWindow,
      visible,
      candidates,
      reason,
      priority,
    }).catch(() => null);
  };
  return new Promise((resolve) => {
    const invoke = () => {
      run().finally(() => resolve());
    };
    if ("requestIdleCallback" in window) {
      window.requestIdleCallback(invoke, { timeout: 1000 });
      return;
    }
    window.setTimeout(invoke, 300);
  });
}

export function schedulePageWarmup({ page, instrumentId, timeframe, instruments = [], reason = "first_paint_warmup" }) {
  const important = [instrumentId, "btc-usdt-perp", "eth-usdt-perp", "sol-usdt-perp", ...instruments]
    .filter(Boolean)
    .filter((value, index, arr) => arr.indexOf(value) === index)
    .slice(0, 5);
  const timeframes = [timeframe, "1h", "4h", "1d"]
    .map((item) => (item === "1M" ? "30d" : item))
    .filter(Boolean)
    .filter((value, index, arr) => arr.indexOf(value) === index);
  const jobs = [];
  important.forEach((targetInstrument, i) => {
    timeframes.forEach((targetTimeframe, j) => {
      jobs.push(async () => {
        if (!shouldFireHint(hintKey([page, targetInstrument, targetTimeframe, "default", reason]))) {
          return;
        }
        // 任务之间留间隔：warmup 是后台预热，不应在首屏窗口连发。
        await waitForAbortableDelay(HINT_JOB_SPACING_MS);
        await api.precomputeHint({
          current_page: page,
          instrument_id: targetInstrument,
          timeframe: targetTimeframe,
          view_window: "default",
          visible: i === 0 && j === 0,
          candidates: ["analysis", "structure", "alerts", "monitoring"],
          reason,
          priority: i === 0 ? 5 : 7,
        }).catch(() => null);
      });
    });
  });
  const run = () => jobs.reduce((chain, job) => chain.then(job), Promise.resolve());
  if ("requestIdleCallback" in window) {
    window.requestIdleCallback(() => run(), { timeout: 1500 });
  } else {
    window.setTimeout(() => run(), 500);
  }
}

/**
 * Submit the analysis page's default 5 x 5 cache matrix without allowing
 * background combinations to outrank the combination the user can see.
 * Submission is intentionally sequential: the server owns execution
 * concurrency and SQLite keeps a single writer boundary.
 */
export function buildAnalysisWarmupPairs({ instruments = [], selectedInstrumentId, selectedTimeframe } = {}) {
  const instrumentIds = instruments
    .map((item) => typeof item === "string" ? item : item?.id)
    .filter(Boolean)
    .filter((value, index, values) => values.indexOf(value) === index)
    .slice(0, 5);
  const timeframes = ["1h", "4h", "1d", "1w", "30d"];
  const selectedTf = selectedTimeframe === "1M" ? "30d" : selectedTimeframe;
  const pairs = [];
  const addPair = (instrumentId, timeframe, priority) => {
    if (!instrumentId || !timeframe) return;
    const key = `${instrumentId}:${timeframe}`;
    if (pairs.some((item) => item.key === key)) return;
    pairs.push({ key, instrumentId, timeframe, priority });
  };

  addPair(selectedInstrumentId, selectedTf, 3);
  timeframes.forEach((timeframe) => addPair(selectedInstrumentId, timeframe, 5));
  instrumentIds.forEach((instrumentId) => addPair(instrumentId, selectedTf, 6));
  instrumentIds.forEach((instrumentId) => {
    timeframes.forEach((timeframe) => addPair(instrumentId, timeframe, 8));
  });
  return pairs;
}

export function scheduleAnalysisMatrixWarmup({
  instruments = [],
  selectedInstrumentId,
  selectedTimeframe,
  signal,
  reason = "analysis_matrix_idle_warmup",
} = {}) {
  const pairs = buildAnalysisWarmupPairs({ instruments, selectedInstrumentId, selectedTimeframe });

  const run = async () => {
    let fired = 0;
    for (const pair of pairs) {
      if (signal?.aborted) return;
      if (!shouldFireHint(hintKey(["analysis", pair.instrumentId, pair.timeframe, "default", reason]))) {
        continue;
      }
      // 任务之间留间隔：矩阵预热是后台工作，不应与首屏数据请求抢事件循环。
      if (fired > 0) {
        await waitForAbortableDelay(HINT_JOB_SPACING_MS, signal).catch(() => null);
        if (signal?.aborted) return;
      }
      fired += 1;
      try {
        await api.precomputeHint({
          current_page: "analysis",
          instrument_id: pair.instrumentId,
          timeframe: pair.timeframe,
          view_window: "default",
          visible: pair.instrumentId === selectedInstrumentId && pair.timeframe === selectedTf,
          candidates: ["analysis"],
          reason,
          priority: pair.priority,
        }, { signal, timeoutMs: 10000 });
      } catch (error) {
        if (error?.name === "AbortError") return;
      }
    }
  };

  if ("requestIdleCallback" in window) {
    window.requestIdleCallback(() => void run(), { timeout: 1500 });
  } else {
    window.setTimeout(() => void run(), 500);
  }
}
