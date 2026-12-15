// app/static/pages/strategy/index.js
import { api, invalidateCache } from "../../core/api.js";
import { appState } from "../../core/state.js";
import {
  escapeHtml, formatNumber, formatDateTime, setRoot,
  errorState, loadingState, revealContentOnce,
} from "../../core/dom.js";
import { normalizeUnifiedStrategy } from "./adapter.js?v=e9-refresh-job-v1";
import { renderScanMatrix, bindScanMatrix, summarizeMatrixCells } from "./renderScanMatrix.js?v=opportunity-matrix-v3";
import { renderScanRanked, bindScanRanked } from "./renderScanRanked.js";
import { hasValidExecutionLevels } from "./executionLevels.js";
import { openDetailPanel } from "./renderDetailPanel.js";
import { readOpportunityUrl, writeOpportunityUrl, isRestorableOpportunity } from "./opportunityUrl.js";
import { mountPageGuide } from "../../ui/pageGuideFab.js";
import { FRESHNESS_STATUS_TEXT } from "../../core/freshness.js";
import { waitForAbortableDelay } from "../../core/precompute.js";

let mounted = false;
let activeController = null;
let pageLifetime = null;
let scanPollGeneration = 0;
let detailLoadController = null; // 2026-08-11: abort previous detail panel requests
let activeDetailPanelClose = null;
let scanData = null; // cached ScanResult for resume
let pendingUrlRestore = null;
let suppressUrlWrite = false;
// 2026-08-11: debounce matrix cell clicks to prevent rapid-fire panel opens
let strategyDebounceTimer = null;

// UI3-COPY-001: waiting must answer "computing, waiting, or failed?" with
// real facts only — the published snapshot's age and per-state cell counts.
// No progress bars, no percentages: the backend does not expose per-cell
// task progress, so none is invented.
function scanAgeMinutes(iso) {
  const ts = Date.parse(iso || "");
  if (!Number.isFinite(ts)) return null;
  return Math.max(0, Math.round((Date.now() - ts) / 60000));
}

function scanAgeText(minutes) {
  if (minutes === null) return "";
  if (minutes < 1) return "1 分钟内";
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} 小时 ${rest} 分钟前` : `${hours} 小时前`;
}

function scanStatusLine(data, summary) {
  const parts = [];
  const age = scanAgeMinutes(data?.scanned_at);
  const ageText = scanAgeText(age);
  if (ageText) parts.push(`快照生成于 ${ageText}`);
  if (summary?.pending) {
    const status = data?.cache_meta?.refresh_job?.status;
    parts.push(status === "failed" ? `${summary.pending} 个单元更新失败`
      : status === "success" ? `${summary.pending} 个单元数据不足`
      : `${summary.pending} 个单元数据准备中`);
  }
  if (summary?.stale) parts.push(`${summary.stale} 个单元快照更新中`);
  if (!parts.length) return "";
  const updating = data?.cache_meta?.source === "stale_revalidating";
  const job = data?.cache_meta?.refresh_job;
  const active = job && ["queued", "running"].includes(job.status);
  const incomplete = (summary?.pending || 0) + (summary?.stale || 0);
  if (active && appState.instruments.some(({ code }) => job.phase === `building_${code.toLowerCase()}`)) {
    parts.push(`正在计算 ${job.phase.slice(9).toUpperCase()}`);
  }
  const tail = active ? "正在更新分析"
    : job?.status === "failed" ? "本轮更新失败，系统将自动重试"
    : job?.status === "success" && incomplete ? "部分周期数据不足"
    : updating ? "更新中" : "";
  return `
    <p class="scan-status-line" data-state="${updating ? "updating" : "steady"}">
      ${escapeHtml([...parts, tail].filter(Boolean).join(" · "))}
    </p>
  `;
}

function renderScanShell() {
  setRoot(`
    <section class="strategy-v2-page strategy-scan-page">
      <section class="strategy-v2-toolbar card">
        <div class="strategy-v2-actions">
          <div class="strategy-scan-view-toggle" role="group" aria-label="机会展示方式"><button type="button" class="secondary" data-scan-view="matrix" aria-pressed="true">机会矩阵</button><button type="button" class="secondary" data-scan-view="ranked" aria-pressed="false">机会列表</button></div>
          <span>合约策略快照</span>
        </div>
        <div class="strategy-v2-actions">

        </div>
      </section>
      <section class="grid strategy-scan-grid">
        <section class="card" id="strategy-scan-matrix-section" aria-label="机会矩阵">
          <div id="strategy-scan-matrix"></div>
        </section>
        <section class="card" id="strategy-scan-ranked-section" aria-label="机会列表" hidden>
          <div id="strategy-scan-ranked"></div>
        </section>
      </section>
    </section>
  `);
}

function renderScanResults(data) {
  scanData = data;

  // Status bar removed — strategy page no longer shows a persistent status/banner.
  // Matrix is the canonical scan result. Deriving the ranked list and banner
  // from the same cells prevents stale cached `ranked` data from contradicting
  // the matrix shown in the alternate view.
  const matrix = Array.isArray(data.matrix) ? data.matrix : [];
  const visibleInstrumentIds = new Set(appState.instruments.map((item) => item.id));
  const visibleMatrix = matrix.filter((item) => visibleInstrumentIds.has(item?.instrument_id))
    .map((item) => ({ ...item, refresh_status: data?.cache_meta?.refresh_job?.status }));
  const ranked = visibleMatrix
    .filter((item) => (
      item?.cache_state === "fresh"
      && item?.qualified === true
      && hasValidExecutionLevels(item)
      && ["LONG", "SHORT"].includes(item?.direction)
    ))
    .sort((a, b) => Number(b.score || 0) - Number(a.score || 0));
  // The API can omit a cell entirely. Count the same instrument/timeframe
  // combinations shown by the matrix so an absent cell cannot disappear from
  // the ranked list's data-availability summary.
  const summaryMatrix = appState.instruments.flatMap((instrument) =>
    ["1w", "1d", "4h"].map((timeframe) => visibleMatrix.find((item) =>
      item.instrument_id === instrument.id && item.timeframe === timeframe
    ) || { cache_state: "missing" })
  );
  // UI3-STATE-003 / UI3-COPY-001: one aggregate feeds both the ranked empty
  // panel and the persistent scan status line — counts stay consistent.
  const cellSummary = summarizeMatrixCells(summaryMatrix);
  const cellsPending = cellSummary.pending;
  const matrixEl = document.getElementById("strategy-scan-matrix");
  if (matrixEl) {
    const staleNotice = data.cache_meta?.source === "stale_revalidating"
      // UI3-COPY-002: 「旧快照」措辞与全站新鲜度口径一致（core/freshness.js）。
      ? `<div class="data-state data-state-stale">${FRESHNESS_STATUS_TEXT.expired}，扫描更新中。</div>`
      : "";
    matrixEl.innerHTML = scanStatusLine(data, cellSummary) + staleNotice + renderScanMatrix(visibleMatrix, appState.instruments, onSelectOpportunity);
    bindScanMatrix(onSelectOpportunity);
  }

  const rankedEl = document.getElementById("strategy-scan-ranked");
  if (rankedEl) {
    // 2026-07-24 v3: pass hasPending to renderScanRanked so the
    // empty-state copy matches the banner.
    // 2026-09-23: pass the scan age through so a cached matrix built hours
    // ago is labelled as such — a ranked card must not read as a live
    // recommendation when the drawer behind it already moved on.
    // 2026-10-02 (UI3-STATE-003): pass the cell aggregate so the ranked
    // empty panel can show the scan is alive and which gates held cells back.
    rankedEl.innerHTML = (ranked.length ? scanStatusLine(data, cellSummary) : "") + renderScanRanked(ranked, cellsPending > 0, {
      scannedAt: data.scanned_at,
      servedAt: data.cache_meta?.served_at,
      cellSummary,
      refreshStatus: data.cache_meta?.refresh_job?.status,
    });
    bindScanRanked(onSelectOpportunity);
  }
  revealContentOnce(document.querySelector(".strategy-scan-grid"));
  if (pendingUrlRestore) {
    const requested = pendingUrlRestore;
    pendingUrlRestore = null;
    const item = visibleMatrix.find((row) =>
      row.instrument_id === requested.instrumentId && row.timeframe === requested.timeframe
    );
    if (isRestorableOpportunity(item)) {
      _openStrategyDetail(requested.instrumentId, requested.timeframe);
    } else {
      writeOpportunityUrl(null, null);
    }
  }
}

function renderScanLoading(message) {
  const matrixEl = document.getElementById("strategy-scan-matrix");
  if (matrixEl) matrixEl.innerHTML = loadingState(message || "正在计算各品种各周期策略...");
  const rankedEl = document.getElementById("strategy-scan-ranked");
  if (rankedEl) rankedEl.innerHTML = loadingState("等待扫描完成...");
}

// The scan panels are the only live surface on this page (the status rail was
// removed on purpose), so every terminal state has to be written into them.
// Writing the failure into `#strategy-scan-status` — an element that does not
// exist — left the loading dots up forever, which reads as "still working"
// after several minutes of nothing.
function renderScanError(message) {
  const matrixEl = document.getElementById("strategy-scan-matrix");
  if (matrixEl) matrixEl.innerHTML = errorState(message);
  const rankedEl = document.getElementById("strategy-scan-ranked");
  if (rankedEl) rankedEl.innerHTML = `<div class="data-state data-state-empty">系统将自动重新读取。</div>`;
}

// 2026-07-24: cold-load reliability. Shows a banner distinct from the
// regular loading dots so the user knows the system is warming caches
// (not stuck).
function renderWarmingStatus(message) {
  // UI3-COPY-001: warming must say what the system is doing and that the
  // wait is bounded — not a bare spinner.
  renderScanLoading(message || "正在扫描机会…");
}

function onSelectOpportunity(instrumentId, timeframe) {
  // 2026-08-11: debounce rapid cell clicks — only open panel for the
  // final selection, not every intermediate click.
  if (strategyDebounceTimer) {
    clearTimeout(strategyDebounceTimer);
    strategyDebounceTimer = null;
  }
  strategyDebounceTimer = setTimeout(() => {
    strategyDebounceTimer = null;
    _openStrategyDetail(instrumentId, timeframe);
  }, 250);
}

function _openStrategyDetail(instrumentId, timeframe) {
  const selectedCell = scanData?.matrix?.find((item) =>
    item.instrument_id === instrumentId && item.timeframe === timeframe
  );
  const expectedSnapshotKey = selectedCell?.source_snapshot_key;
  // 2026-08-11: AbortController cancels previous detail panel requests
  // when a new cell is clicked before the old one finishes.
  const loadStrategy = async (iid, tf, loadOpts = {}) => {
    // Abort any in-flight detail request from a previous cell click
    detailLoadController?.abort();
    detailLoadController = new AbortController();
    const signal = loadOpts.signal ? AbortSignal.any([detailLoadController.signal, loadOpts.signal]) : detailLoadController.signal;

    const force = loadOpts.force ?? false;
    // Every opening must reach the server's live-price guard: a cached response
    // can retain executable levels after the quote crosses the stop. Refresh
    // reads are distinguished separately so initial snapshot identity is still
    // checked against the selected matrix cell.
    const isRefreshRead = loadOpts.bypassCache ?? false;
    const unifiedTimeoutMs = loadOpts.timeoutMs ?? (force ? 60000 : 15000);
    // Only the published strategy contributes to this decision. The three
    // auxiliary dashboards previously delayed it solely for a health ledger.
    const payload = await api.getUnifiedStrategy(iid, { force, bypassCache: true, timeoutMs: unifiedTimeoutMs, signal });
    if (signal.aborted) throw new DOMException("详情已关闭", "AbortError");

    const code = appState.instruments.find((i) => i.id === iid)?.code || iid;
    // Initial selection must match the matrix. A tracked rebuild can publish
    // a new identity; its decision must not inherit the old scan gate.
    if (!force && !isRefreshRead && expectedSnapshotKey && payload?.snapshot_key !== expectedSnapshotKey) {
      activeDetailPanelClose?.();
      pendingUrlRestore = null;
      void loadScan(false, { _skipRetry: true });
      throw new DOMException("扫描快照已更新", "AbortError");
    }
    const model = normalizeUnifiedStrategy(payload || {}, {});
    model.instrument_code = code;
    model.selected_timeframe = tf;
    model.scan_item = payload?.snapshot_key === expectedSnapshotKey ? selectedCell : null;
    model.data_access = { unified: payload };
    return model;
  };
  activeDetailPanelClose = openDetailPanel(instrumentId, timeframe, loadStrategy, () => {
    activeDetailPanelClose = null;
    detailLoadController?.abort();
    detailLoadController = null;
    if (!suppressUrlWrite) writeOpportunityUrl(null, null);
  });
  writeOpportunityUrl(instrumentId, timeframe);
}

// A forced scan rebuilds every instrument's unified strategy serially
// (SQLite keeps one writer), measured at ~84 s for a 13-instrument
// universe. The old 60 s budget aborted the request mid-rebuild and the
// retry paid the whole cost again — a refresh could never succeed on the
// first attempt, and the matrix stayed on its loading dots throughout.
const FORCE_SCAN_TIMEOUT_MS = 240000;
const CACHED_SCAN_TIMEOUT_MS = 15000;

async function loadScan(force = false, opts = {}) {
  const owner = pageLifetime;
  if (!owner || owner.signal.aborted) return null;
  activeController?.abort();
  const controller = new AbortController();
  activeController = controller;
  const isCurrent = () => mounted && pageLifetime === owner && !owner.signal.aborted
    && activeController === controller && !controller.signal.aborted;
  const timeoutMs = opts.timeoutMs ?? (force ? FORCE_SCAN_TIMEOUT_MS : CACHED_SCAN_TIMEOUT_MS);
  try {
    const data = await api.getStrategyScan({
      force,
      signal: controller.signal,
      timeoutMs,
    });
    if (!isCurrent()) return null;
    // Backend signals "warming" via cache_meta.source
    // when cache is empty + force=false. The warming response has
    // empty matrix / empty ranked — we must NOT treat that as
    // "no opportunities found". Return a tagged object so
    // pollWhileWarming() can keep the warming banner up and retry.
    if (!force && data?.cache_meta?.source === "warming") {
      scanData = data;
      return { __state: "warming", payload: data };
    }
    renderScanResults(data);
    return data;
  } catch (err) {
    if (err?.name === "AbortError" || !isCurrent()) return null;
    console.error("strategy:scan:error", err);
    const timedOut = err?.name === "TimeoutError";
    // 2026-07-24 v2: one retry for transient failures (network blip /
    // 5xx) before showing the error state. Bounded — single retry.
    if (!opts._retried && !opts._skipRetry) {
      console.warn("strategy:scan:retrying once after transient failure");
      renderScanLoading("扫描超时，正在重试...");
      try { await waitForAbortableDelay(2000, owner.signal); } catch { return null; }
      if (!isCurrent()) return null;
      return loadScan(force, { _retried: true, timeoutMs: opts.timeoutMs });
    }
    renderScanError(
      timedOut
        ? `扫描超时（已等待 ${Math.round(timeoutMs / 1000)} 秒），系统将自动重读。`
        : "扫描失败，系统将自动重试。"
    );
    return null;
  }
}

// 2026-07-24 v2: poll the backend while it returns 'warming'.
// Up to WARMING_RETRY_LIMIT attempts at WARMING_RETRY_DELAY_MS apart.
// Each attempt calls loadScan(); warming responses keep the warming state
// up, data responses go through the normal render path, errors render the
// error state (which loadScan handles internally).
const WARMING_RETRY_LIMIT = 6;
const WARMING_RETRY_DELAY_MS = 5000;

async function pollWhileWarming(attempt = 0, owner = pageLifetime, generation = scanPollGeneration) {
  const isCurrent = () => mounted && owner && pageLifetime === owner && !owner.signal.aborted
    && generation === scanPollGeneration;
  if (!isCurrent()) return;
  if (attempt >= WARMING_RETRY_LIMIT) {
    // Graceful give-up. Distinct from the error state — this means
    // "the system is just slow, please manually retry", NOT a fault.
    renderScanError(
      "数据准备超时（约30秒），系统将自动重读。"
    );
    return;
  }
  try { await waitForAbortableDelay(WARMING_RETRY_DELAY_MS, owner.signal); } catch { return; }
  if (!isCurrent()) return;
  const result = await loadScan(false, { timeoutMs: 90000, _skipRetry: true });
  if (!isCurrent()) return;
  if (result && result.__state === "warming") {
    void pollWhileWarming(attempt + 1, owner, generation);
    return;
  }
  // loadScan already rendered real data or the error state.
}

export async function renderStrategy({ commands } = {}) {
  mounted = true;
  pendingUrlRestore = readOpportunityUrl();
  if (!pendingUrlRestore && new URLSearchParams(window.location.search).has("opportunity")) {
    writeOpportunityUrl(null, null);
  }
  renderScanShell();
  const commandDisposers = [];
  const commandLifetime = new AbortController();
  pageLifetime?.abort();
  pageLifetime = commandLifetime;
  scanPollGeneration += 1;
  function setScanView(view) {
    document.getElementById('strategy-scan-matrix-section').hidden=view!=='matrix';
    document.getElementById('strategy-scan-ranked-section').hidden=view!=='ranked';
    document.querySelectorAll('[data-scan-view]').forEach(item=>item.setAttribute('aria-pressed',String(item.dataset.scanView===view)));
  }
  document.querySelectorAll('[data-scan-view]').forEach(button=>button.addEventListener('click',()=>setScanView(button.dataset.scanView),{signal:commandLifetime.signal}));


  // 2026-08-17: delayed warming placeholder. When the scan cache is
  // fresh the backend responds in <500ms and we should render results
  // immediately — flashing a warming banner for 200ms then replacing it
  // looks like a glitch. We show warming only if data hasn't arrived
  // after WARMING_DELAY_MS. This keeps the warming signal for genuine
  // cold loads without the flicker on cache hits.
  const WARMING_DELAY_MS = 500;
  let warmingVisible = false;
  let warmingTimer = null;

  function showWarmingDelayed() {
    warmingTimer = setTimeout(() => {
      if (!mounted) return;
      warmingVisible = true;
      renderWarmingStatus();
    }, WARMING_DELAY_MS);
  }

  showWarmingDelayed();

  const focusSection = (id) => () => {
    setScanView(id === "strategy-scan-ranked-section" ? "ranked" : "matrix");
    const element = document.getElementById(id);
    if (element) { element.tabIndex = -1; element.focus({ preventScroll: false }); }
  };
  for (const command of [

    { id: "strategy:focus-matrix", label: "聚焦策略矩阵", run: focusSection("strategy-scan-matrix-section") },
    { id: "strategy:focus-ranked", label: "聚焦策略排名", run: focusSection("strategy-scan-ranked-section") },
    { id: "strategy:close-detail", label: "关闭策略详情", enabled: () => Boolean(activeDetailPanelClose), run: () => activeDetailPanelClose?.() },
  ]) if (commands) commandDisposers.push(commands.register(command));

  const guideFab = mountPageGuide("ai-strategy");

  // Auto-scan on mount (force=false). If the first scan returns
  // 'warming', kick off the bounded poll loop instead of treating the
  // empty matrix as a real "no opportunities" result.
  //
  // Read the background-published scan every 60 s. The cross-page verdict
  // can change without a new scan row, so include its source timestamps in
  // the render key. Visibility changes pause the timer; unmount cancels it.
  const LIVE_REFRESH_MS = 60000;
  let liveRefreshTimer = null, liveReadBusy = false, initialScanBusy = true;
  let liveReadController = null;
  function scheduleLiveRefresh(delay = null) {
    if (!mounted || commandLifetime.signal.aborted || document.hidden) return;
    if (liveRefreshTimer) clearTimeout(liveRefreshTimer);
    liveRefreshTimer = setTimeout(async () => {
      liveRefreshTimer = null;
      if (!mounted || document.hidden) { scheduleLiveRefresh(); return; }
      if (initialScanBusy || liveReadBusy) { scheduleLiveRefresh(1500); return; }
      liveReadBusy = true;
      liveReadController = new AbortController();
      const signal = AbortSignal.any([commandLifetime.signal, liveReadController.signal]);
      try {
        const receipt = scanData?.cache_meta?.refresh_job;
        const renderKey = (item) => JSON.stringify([
          item?.scanned_at,
          item?.cache_meta?.source,
          item?.cache_meta?.refresh_job,
        ]);
        // A slow or failed job-status endpoint must not hide assets already
        // published by the scan. Keep tracking the job and read the scan in
        // parallel; after a terminal receipt, bypass the cache and read again.
        const jobRead = receipt?.job_id && ["queued", "running"].includes(receipt.status)
          ? api.getRefreshJob(receipt.job_id, { signal }).catch((err) => {
              if (err?.name !== "AbortError") console.warn("strategy:scan:job-status", err?.message || err);
              return null;
            })
          : null;
        const readPublishedScan = async () => {
          invalidateCache("/strategy/scan");
          const data = await api.getStrategyScan({ signal, timeoutMs: 30000 });
          if (!mounted || signal.aborted || !data) return;
          if (data?.cache_meta?.source === "warming") {
            scanData = data;
            renderWarmingStatus(data?.cache_meta?.message);
          } else if (renderKey(data) !== renderKey(scanData)) {
            renderScanResults(data);
          }
        };
        await readPublishedScan();
        const job = await jobRead;
        if (!signal.aborted && ["success", "failed"].includes(job?.status)) {
          await readPublishedScan();
        }
      } catch (err) {
        if (err?.name !== "AbortError") console.warn("strategy:scan:live-refresh", err?.message || err);
      } finally {
        // Abort the parallel status request if the scan failed or the page left.
        liveReadController?.abort();
        liveReadBusy = false;
        liveReadController = null;
        scheduleLiveRefresh();
      }
    }, delay ?? (["queued", "running"].includes(scanData?.cache_meta?.refresh_job?.status)
      ? 1500 : LIVE_REFRESH_MS));
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      clearTimeout(liveRefreshTimer); liveRefreshTimer = null; liveReadController?.abort();
    } else if (mounted) scheduleLiveRefresh(0);
  }, { signal: commandLifetime.signal });
  window.addEventListener("popstate", () => {
    if (!mounted || window.location.pathname !== "/strategy-page") return;
    suppressUrlWrite = true;
    activeDetailPanelClose?.();
    suppressUrlWrite = false;
    pendingUrlRestore = readOpportunityUrl();
    if (!pendingUrlRestore && new URLSearchParams(window.location.search).has("opportunity")) {
      writeOpportunityUrl(null, null);
    }
    if (scanData && pendingUrlRestore) renderScanResults(scanData);
  }, { signal: commandLifetime.signal });
  scheduleLiveRefresh();
  window.addEventListener("online", () => scheduleLiveRefresh(0), {signal: commandLifetime.signal});
  const scanPromise = (async () => {
    let first;
    try { first = await loadScan(false); } finally { initialScanBusy = false; }
    if (commandLifetime.signal.aborted || pageLifetime !== commandLifetime) return null;
    // Data arrived — cancel the delayed-warming timer so the banner
    // never flashes if it hasn't appeared yet.
    if (warmingTimer) { clearTimeout(warmingTimer); warmingTimer = null; }
    if (first && first.__state === "warming") {
      // Genuine cold load — show warming now (data path will replace it
      // once the poll loop gets a real result).
      warmingVisible = true;
      renderWarmingStatus(first.payload?.cache_meta?.message);
      if (!first.payload?.cache_meta?.refresh_job) void pollWhileWarming(0);
    }
    scheduleLiveRefresh();
    return first;
  })();

  return {
    mount: async () => {
      if (scanData) renderScanResults(scanData);
      else {
        // The SPA considers mount() part of the navigation critical path.
        // Waiting for a cold strategy scan here keeps main.js in its
        // `spaNavigationInFlight` state for up to 120 seconds, so every nav
        // click is merely queued and the user appears trapped on this page.
        // The stable warming shell is already mounted above; let the scan
        // continue in the background and let unmount() abort it immediately
        // when the user leaves.
        void scanPromise;
      }
    },
    unmount: async () => {
      commandLifetime.abort();
      if (pageLifetime === commandLifetime) {
        pageLifetime = null;
        scanPollGeneration += 1;
      }
      commandDisposers.forEach((dispose) => dispose());
      guideFab.unmount();
      mounted = false;
      pendingUrlRestore = null;
      if (warmingTimer) { clearTimeout(warmingTimer); warmingTimer = null; }
      if (liveRefreshTimer) { clearTimeout(liveRefreshTimer); liveRefreshTimer = null; }
      activeDetailPanelClose?.();
      activeDetailPanelClose = null;
      if (strategyDebounceTimer) { clearTimeout(strategyDebounceTimer); strategyDebounceTimer = null; }
      activeController?.abort();
      activeController = null;
      detailLoadController?.abort();
      detailLoadController = null;
    },
    pause: async () => {},
    resume: async () => {
      if (mounted) scheduleLiveRefresh(0);
    },
  };
}

export default renderStrategy;
