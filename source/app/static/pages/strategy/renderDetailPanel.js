import { mountAutomaticRead } from "../../ui/automaticRead.js";
import { escapeHtml, loadingState, errorState, formatDateTime } from "../../core/dom.js";
import { api } from "../../core/api.js";
import { renderEventWatch } from "./renderEventWatch.js?v=compact-v3";
import { renderTimeframeFocus } from "./renderTimeframeFocus.js?v=period-v1";
import { renderPeriodOpportunity } from "./renderPeriodOpportunity.js?v=period-v2";
import { registerOverlay, LAYER, isTopOverlay } from "../../ui/overlayCoordinator.js";

const helpers = {
  escapeHtml,
  formatNumber: (v, d) => {
    if (v == null || v === "") return "—";
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(d ?? 2) : "—";
  },
  // The drawer used to re-stub this as a pass-through, so the overview printed
  // raw ISO strings ("2026-09-22T09:20:45.583117+00:00") for 生成时间 /
  // 策略时间 / 价格时间. core/dom.js owns the user-facing time policy
  // (Beijing, minute precision, no zone suffix) — use it.
  formatDateTime,
  emptyState: (msg) => `<div class="data-state data-state-empty">${escapeHtml(msg)}</div>`,
  errorState: (msg) => `<div class="data-state data-state-error">${escapeHtml(msg)}</div>`,
};

let dismissActiveDetailPanel = null;

function renderSnapshotNote(model) {
  const utc = (value) => {
    const date = value ? new Date(value) : null;
    return date && Number.isFinite(date.getTime()) ? `${date.toISOString().slice(0, 16).replace("T", " ")} UTC` : "时间未提供";
  };
  return `<footer class="strategy-detail-provenance"><span>策略快照 ${escapeHtml(utc(model.strategy_as_of || model.generated_at))}</span>${model.price_as_of ? `<span>价格截至 ${escapeHtml(utc(model.price_as_of))}</span>` : ""}</footer>`;
}

// Availability remains separate from the market conclusion; internal cache
// codes do not belong in the decision reading path.
function renderDegradedBanner(model) {
  const components = Array.isArray(model.degraded_components) && model.degraded_components.length
    ? model.degraded_components
    : ["strategy_unified_cache_missing"];
  const reasonLabel = {
    strategy_unified_cache_missing: "统一策略缓存尚未生成",
    structure: "形态结构数据缺失",
    cross_horizon: "跨周期合成数据缺失",
    risk_gate: "风险门禁未启用",
    trade_plan: "执行计划合成失败",
    evidence: "证据链生成失败",
    narrative: "叙事生成失败",
    price_structure: "价格结构维度缺失",
  };
  const reasons = [...new Set(components.map((c) => reasonLabel[c] || "部分周期证据缺失"))].join("；");
  return `
    <aside class="strategy-detail-availability" role="status">
      <p><strong>证据不完整</strong> · ${escapeHtml(reasons)}</p>

    </aside>
  `;
}

function hasPublishedDetail(model) {
  if (!model) return false;
  if (model?.selected_timeframe) return Boolean(model.opportunity_decisions?.[model.selected_timeframe]);
  const snapshotId = String(model.market_decision_snapshot?.snapshot_id || "");
  const hasSnapshot = Boolean(snapshotId && snapshotId !== "-" && !snapshotId.startsWith("missing:"));
  const hasTimeframes = Array.isArray(model.timeframe_stack) && model.timeframe_stack.length > 0;
  const hasCoverage = Array.isArray(model.signal_coverage) && model.signal_coverage.length > 0;
  const hasCrossValidation = Array.isArray(model.cross_validation?.matrix)
    && model.cross_validation.matrix.length > 0;
  return hasSnapshot || hasTimeframes || hasCoverage || hasCrossValidation;
}

// Two different situations both render as "the plan is not actionable", and the
// drawer has to tell them apart:
//
//   1. The snapshot itself is missing / warming / expired. The read path
//      enqueues precompute work, so re-reading a few seconds later returns the
//      new snapshot. Waiting is the right move.
//   2. The snapshot is fresh, but the live mark price has left the plan's
//      levels behind (recompute_status=enqueued from the price guard). The
//      plan's levels are structural, so a rebuild reproduces the same
//      geometry: the answer will not change by waiting. Polling here is what
//      kept "正在重新推演" on screen for minutes with nothing behind it.
function detailRebuildPending(model) {
  if (!model) return true;
  const cacheState = String(model.cache_state || "").toLowerCase();
  if (["missing", "warming", "error", "stale", "stale_revalidating"].includes(cacheState)) return true;
  return !cacheState && !hasPublishedDetail(model);
}

function renderPendingDetail(model) {
  const components = Array.isArray(model.degraded_components) && model.degraded_components.length
    ? model.degraded_components
    : ["strategy_unified_cache_missing"];
  const reasonLabel = {
    strategy_unified_cache_missing: "统一策略快照尚未发布",
    structure: "形态结构数据未就绪",
    cross_horizon: "跨周期合成未就绪",
    risk_gate: "风险门禁尚未生成",
    trade_plan: "执行计划尚未生成",
    evidence: "证据链尚未生成",
    narrative: "研究摘要尚未生成",
    price_structure: "价格结构尚未生成",
  };
  const reason = [...new Set(components.map((key) => reasonLabel[key] || "部分周期输入未就绪"))].join("、");
  const refreshState = String(model.refresh_state || "missing").toLowerCase();
  const prewarmStatus = String(model.prewarm_status || "enqueued").toLowerCase();
  const queued = ["enqueued", "queued", "running", "requested"].includes(prewarmStatus)
    || ["enqueued", "requested", "warming", "stale_revalidating"].includes(refreshState);
  const buildLabel = queued ? "分析更新中，完成后自动显示" : "等待生成分析";

  return `
    <section class="strategy-detail-pending card" role="status">
      <div class="strategy-detail-pending-copy">
        <h2>策略详情尚未形成</h2>
        <p>${escapeHtml(buildLabel)}</p>
        <small>${escapeHtml(reason)}</small>
      </div>
      <div class="strategy-detail-pending-actions">

      </div>
    </section>
  `;
}

// A6（2026-11-16 交易有效性审查 P2）：报价过期暂停的防抖守卫。
//
// 缺陷背景：price_valid_until 过期后 0ms 定时器正确 suspendPrice，但
// automatic.readNow() 重读到仍声称 READY 的 payload 会先恢复「可按计划执行」
// 再被下一定时器暂停（构造场景 ~0.85s 采样捕获到恢复窗口）。真实读路径
// price_guard 不会以过期报价返回 READY payload，这里是执行读取路径上的
// 防御纵深——渲染前把「时钟已过期却仍声称可执行」的计划直接改写为暂停态。
//
// 规则（对即将渲染的 model 生效，纯函数便于单测）：
//   1. 时钟已过期（price_valid_until ≤ now）的可执行主张 → 改写 PRICE_STALE
//      暂停视图，任何重读都不产生「可按计划执行」的恢复窗口；
//   2. 防抖闩锁：一旦进入报价暂停态（priceSuspended），后续 payload 必须
//      携带未来时钟才能恢复执行视图，缺失/过期时钟一律保持暂停；
//   3. 无时钟且从未暂停的 payload 维持既有渲染行为（不含报价时钟的
//      历史/构造 payload 不因本守卫改变表现）。
function applyQuoteClockGuard(model, timeframe, priceSuspended, now = Date.now()) {
  const period = model?.opportunity_decisions?.[timeframe];
  if (!period) return { model, priceSuspended };
  const executable = Boolean(period.levels_active)
    && ["allow", "conditional"].includes(period.permission);
  if (!executable) return { model, priceSuspended };
  const expires = Date.parse(model?.price_valid_until || "");
  const clockFuture = Number.isFinite(expires) && expires > now;
  if (clockFuture) return { model, priceSuspended: false };
  if (!priceSuspended && !Number.isFinite(expires)) return { model, priceSuspended };
  return {
    priceSuspended: true,
    model: {
      ...model,
      price_freshness: "unavailable",
      price_valid_until: null,
      opportunity_decisions: {
        ...model.opportunity_decisions,
        [timeframe]: {
          ...period,
          status: "PRICE_STALE",
          permission: "observe",
          levels_active: false,
          primary_reason: {
            code: "PRICE_STALE",
            message: "实时价格已过期，暂停执行并等待最新报价。",
          },
        },
      },
    },
  };
}

/**
 * Open the slide-in detail panel for a specific instrument+timeframe.
 * @param {string} instrumentId
 * @param {string} timeframe
 * @param {Function} loadStrategy - async (instrumentId, timeframe, options?) => normalized model
 *        Automatic reads bypass the client cache; source jobs retain their own dedupe.
 * @param {Function} onClose - callback when panel is dismissed
 */
export function openDetailPanel(instrumentId, timeframe, loadStrategy, onClose) {
  const focusOrigin = document.activeElement;
  let layer = null;
  // Close through the registered lifecycle so listeners from the previous
  // drawer cannot survive a rapid switch between matrix cells.
  dismissActiveDetailPanel?.();
  const existingPanel = document.getElementById("strategy-detail-panel");
  const existingOverlay = document.getElementById("strategy-detail-overlay");
  existingPanel?.remove();
  existingOverlay?.remove();

  // Create overlay
  const overlay = document.createElement("div");
  overlay.id = "strategy-detail-overlay";
  overlay.className = "strategy-detail-overlay";
  document.body.appendChild(overlay);

  // Create panel
  const panel = document.createElement("aside");
  panel.id = "strategy-detail-panel";
  panel.className = "strategy-detail-panel";
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-modal", "true");
  panel.setAttribute("aria-labelledby", "strategy-detail-title");
  panel.innerHTML = `
    <div class="strategy-detail-header">
      <button class="strategy-detail-back secondary-button" id="strategy-detail-close">返回扫描</button>
      <div class="strategy-detail-breadcrumb">
        <h2 id="strategy-detail-title">加载中...</h2>
      </div>
      <div class="strategy-detail-header-actions">
        <span class="strategy-detail-refresh" id="strategy-detail-refresh" role="status" hidden></span>

      </div>
    </div>
    <div class="strategy-detail-body" id="strategy-detail-body">
      ${loadingState("正在读取策略快照…")}
    </div>
  `;
  document.body.appendChild(panel);

  // Animate in (next frame after DOM attach)
  requestAnimationFrame(() => {
    panel.classList.add("is-open");
    overlay.classList.add("is-visible");
  });

  // 2026-09-04 (ui-audit P1#2): aria-modal 的对话框必须实现焦点生命周期
  // (§10) — 打开后焦点进入面板,Tab/Shift+Tab 循环约束在面板内,关闭时
  // 由 close() 恢复 focusOrigin。
  const backBtn = panel.querySelector("#strategy-detail-close");
  (backBtn || panel).focus({ preventScroll: true });

  function tabHandler(e) {
    if (!isTopOverlay(panel)) return;
    if (e.key !== "Tab") return;
    const focusables = panel.querySelectorAll(
      'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
    );
    const visible = [...focusables].filter((el) => !el.disabled && el.offsetParent !== null);
    if (!visible.length) return;
    const first = visible[0];
    const last = visible[visible.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || !panel.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !panel.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  }
  document.addEventListener("keydown", tabHandler);

  // 2026-07-25: Track panel mounted + latest model so async rebuild
  // responses don't fight with a stale close timer.
  let lastModel = null;
  let initialReadPending = true;
  let refreshTimer = null;
  let priceExpiryTimer = null;
  // A6 防抖闩锁：报价暂停后必须见到未来时钟才恢复执行视图。
  let priceSuspended = false;
  let jobPollBusy = false;
  let refreshNoteTimer = null;
  let awaitingPublication = false;
  let publicationBaseKey = null;
  let refreshAttempts = 0;
  // 2026-10-11 (E9): AbortController for the tracked rebuild-job poll. The
  // backend returns a refresh_job receipt on cold/stale/forced reads; the
  // panel closes must abort that poll too (§九.2 — no orphan timers).
  let jobController = null;

  // A stale/unpublished snapshot resolves on its own once the queued precompute
  // finishes, so the panel re-reads instead of leaving the user to guess
  // whether anything is happening. Bounded: after the attempts are spent the
  // panel returns to the slower visible-page reader.
  const REFRESH_INTERVAL_MS = 5000;
  const REFRESH_MAX_ATTEMPTS = 9;

  function setRefreshNote(text) {
    if (refreshNoteTimer) clearTimeout(refreshNoteTimer);
    refreshNoteTimer = null;
    const note = panel.querySelector("#strategy-detail-refresh");
    if (!note) return;
    note.textContent = text || "";
    note.hidden = !text;
  }

  function stopRefreshPoll() {
    if (refreshTimer) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }
  }

  function modelKey(model) {
    const period = model?.opportunity_decisions?.[timeframe] || {};
    return JSON.stringify([
      model?.snapshot_key || model?.generated_at || "",
      model?.cache_state || "",
      model?.recompute_status || "",
      model?.price_as_of || "",
      model?.price_freshness || "",
      model?.price_valid_until || "",
      period.status || "",
      period.permission || "",
      period.levels_active,
      period.primary_reason?.code || "",
    ]);
  }

  function suspendPrice(message) {
    const period = lastModel?.opportunity_decisions?.[timeframe];
    if (!period || !period.levels_active || !["allow", "conditional"].includes(period.permission)) return;
    // A6：暂停即上闩——没有未来报价时钟的 payload 不得恢复执行视图。
    priceSuspended = true;
    // This is a temporary read-view restriction, not a new market decision or
    // a modification to the published strategy snapshot.
    applyModel({
      ...lastModel,
      price_freshness: "unavailable",
      price_valid_until: null,
      opportunity_decisions: {
        ...lastModel.opportunity_decisions,
        [timeframe]: {
          ...period,
          status: "PRICE_STALE",
          permission: "observe",
          levels_active: false,
          primary_reason: { code: "PRICE_STALE", message },
        },
      },
    });
  }

  function schedulePriceExpiry(model) {
    if (priceExpiryTimer !== null) clearTimeout(priceExpiryTimer);
    priceExpiryTimer = null;
    const period = model?.opportunity_decisions?.[timeframe];
    const expires = Date.parse(model?.price_valid_until || "");
    if (!Number.isFinite(expires) || !period?.levels_active
      || !["allow", "conditional"].includes(period.permission)) return;
    priceExpiryTimer = setTimeout(() => {
      priceExpiryTimer = null;
      if (!panel.isConnected) return;
      suspendPrice("实时价格已过期，暂停执行并等待最新报价。");
      automatic.readNow();
    }, Math.max(0, expires - Date.now()));
  }

  function scheduleRefreshPoll() {
    stopRefreshPoll();
    if (!detailRebuildPending(lastModel)) return;
    if (!panel.querySelector("#strategy-detail-body")?.isConnected) return;
    if (refreshAttempts >= REFRESH_MAX_ATTEMPTS) {
      setRefreshNote("仍在分析，系统将自动重读");
      return;
    }
    // 2026-10-11 (E9): when the served payload carries an active rebuild-job
    // receipt, poll the cheap job endpoint instead of blind full-payload
    // re-reads; the payload is fetched once after the job publishes.
    const receipt = lastModel?.refresh_job;
    if (receipt?.job_id && ["queued", "running"].includes(String(receipt.status || "").toLowerCase())) {
      setRefreshNote("分析更新中");
      refreshTimer = setTimeout(() => {
        refreshTimer = null;
        void pollRefreshJob(receipt);
      }, Math.max(250, Number(receipt.poll_after_ms) || 750));
      return;
    }
    if (refreshAttempts === 0) {
      // Say it before the first tick: a panel that shows a stale plan with no
      // hint of activity is what made the user wait minutes on nothing.
      setRefreshNote("数据尚未就绪，本面板会自动刷新");
    }
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      void refreshDetail();
    }, REFRESH_INTERVAL_MS);
  }

  // 2026-10-11 (E9): track a targeted rebuild job to completion, then do
  // exactly one bypass re-read so the drawer converges on the published
  // snapshot (loadStrategy re-checks snapshot identity). Bounded like the
  // payload poll; aborted when the panel closes (no orphan timers, §九.2).
  async function pollRefreshJob(receipt) {
    if (jobPollBusy) return;
    jobPollBusy = true;
    try {
    if (!receipt?.job_id) return;
    if (!panel.querySelector("#strategy-detail-body")?.isConnected) return;
    if (refreshAttempts >= REFRESH_MAX_ATTEMPTS) {
      setRefreshNote("仍在分析，系统将自动重读");
      return;
    }
    refreshAttempts += 1;
    jobController?.abort();
    const controller = new AbortController();
    jobController = controller;
    let state = receipt;
    for (let attempt = 0; attempt < 80; attempt += 1) {
      if (controller.signal.aborted) return;
      if (String(state.status) === "success") {
        if (!panel.querySelector("#strategy-detail-body")?.isConnected) return;
        awaitingPublication = true;
        publicationBaseKey = lastModel?.snapshot_key || null;
        if (lastModel) lastModel = { ...lastModel, refresh_job: state };
        setRefreshNote("后台任务完成，正在读取新快照…");
        await refreshDetail();
        return;
      }
      if (state.status === "failed" || state.status === "missing") {
        setRefreshNote(`后台任务失败：${state.error || "未知错误"}，系统将自动重读`);
        return;
      }
      const delay = Math.max(250, Number(state.poll_after_ms) || 750);
      const aborted = await new Promise((resolve) => {
        const timer = setTimeout(() => {
          controller.signal.removeEventListener("abort", onAbort);
          resolve(false);
        }, delay);
        const onAbort = () => {
          clearTimeout(timer);
          resolve(true);
        };
        if (controller.signal.aborted) onAbort();
        else controller.signal.addEventListener("abort", onAbort, { once: true });
      });
      if (aborted) return;
      try {
        state = await api.getRefreshJob(receipt.job_id, { signal: controller.signal });
      } catch (err) {
        if (err?.name === "AbortError") return;
        // Transient status-query failure: fall back to the payload poll
        // instead of abandoning the wait.
        scheduleRefreshPoll();
        return;
      }
    }
    setRefreshNote("后台任务等待超时，系统将自动重读");
      } finally { jobPollBusy = false; }
  }

  async function refreshDetail() {
    const previousKey = modelKey(lastModel);
    refreshAttempts += 1;
    setRefreshNote(`数据更新中，本面板会自动刷新（${refreshAttempts}/${REFRESH_MAX_ATTEMPTS}）`);
    let next = null;
    try {
      // bypassCache: the client keeps a 30 s copy of /strategy/unified. Without
      // it this poll would re-read that copy, see no change, and give up while
      // the fresh snapshot was already published server-side.
      next = await loadStrategy(instrumentId, timeframe, { bypassCache: true });
    } catch (err) {
      if (err?.name === "AbortError") return;
      console.warn("strategy:detail:refresh:error", err);
    }
    const body = panel.querySelector("#strategy-detail-body");
    if (!body?.isConnected) return;
    if (!next) {
      scheduleRefreshPoll();
      return;
    }
    // A successful job receipt can precede the read replica/cache publication.
    // Never reactivate the old identity or accept an unpublished placeholder.
    if (awaitingPublication) {
      const nextKey = String(next.snapshot_key || "");
      if (!hasPublishedDetail(next) || !nextKey || nextKey.startsWith("missing:")
        || nextKey === publicationBaseKey) {
        setRefreshNote("新快照尚未读到，正在重试");
        scheduleRefreshPoll();
        return;
      }
      awaitingPublication = false;
      publicationBaseKey = null;
    }
    if (modelKey(next) !== previousKey) {
      applyModel(next);
    } else {
      lastModel = next;
    }
    if (!detailRebuildPending(lastModel)) {
      // The snapshot arrived — say so once, then get out of the way. Scoped to
      // this panel: a reload during the 4 s must not clear the new drawer's note.
      setRefreshNote("已更新为最新快照");
      refreshNoteTimer = setTimeout(() => {
        refreshNoteTimer = null;
        if (panel.isConnected) setRefreshNote("");
      }, 4000);
      return;
    }
    scheduleRefreshPoll();
  }

  function applyModel(model) {
    if (!hasPublishedDetail(model) && hasPublishedDetail(lastModel)) {
      // A job receipt is availability metadata, never a replacement for the
      // published plan. Keep its original identity, levels and source clocks.
      model = { ...lastModel, cache_state: "stale_revalidating",
        refresh_job: model.refresh_job, refresh_state: model.refresh_state,
        prewarm_status: model.prewarm_status };
    }
    // A6：渲染前先过报价时钟守卫——过期/被闩锁的可执行主张直接落暂停视图，
    // 任何重读都不会闪回「可按计划执行」。
    const guarded = applyQuoteClockGuard(model, timeframe, priceSuspended);
    priceSuspended = guarded.priceSuspended;
    model = guarded.model;
    lastModel = model;
    renderBody(model);
    schedulePriceExpiry(model);
    if (!detailRebuildPending(model)) {
      refreshAttempts = 0;
      setRefreshNote("");
    }
    scheduleRefreshPoll();
  }

  function renderBody(model) {
    const title = panel.querySelector("#strategy-detail-title");
    const body = panel.querySelector("#strategy-detail-body");
    if (!body) return;
    const disclosures = new Map([...body.querySelectorAll("details")].map((detail) =>
      [detail.querySelector("summary")?.textContent.trim(), detail.open]));

    const instCode = model.instrument_code || instrumentId;
    const opportunity = model.opportunity_decisions?.[timeframe];
    const pending = !hasPublishedDetail(model) || !opportunity;
    // The matrix and the selected-period section both use this node. The
    // unified trade decision below it answers a different question: whether
    // the complete cross-period gate permits an order.
    const cellNode = (model.timeframe_stack || []).find(
      (node) => String(node?.timeframe || "") === String(timeframe || "")
    );
    const cellDir = String(opportunity?.side || cellNode?.direction || "").toUpperCase();
    const cellDirLabel = cellDir === "LONG" ? "做多" : cellDir === "SHORT" ? "做空" : "";
    const eligible = opportunity?.status === "READY" && opportunity?.permission === "allow"
      && model.scan_item?.qualified !== false && !["stale", "stale_revalidating"].includes(model.cache_state);
    const dataPending = ["WAIT_DATA", "PRICE_UNAVAILABLE", "PRICE_STALE"].includes(opportunity?.status);
    const dirLabel = pending
      ? "数据准备中"
      : dataPending ? "数据待更新"
        : ["stale", "stale_revalidating"].includes(model.cache_state) ? "旧计划待更新"
          : eligible ? cellDirLabel : "无交易机会";
    if (title) {
      title.textContent = `${instCode} · ${timeframe} · ${dirLabel}`;
      title.removeAttribute("title");
    }

    // A cold-cache response is system availability, not a market conclusion.
    // Do not manufacture a 0.00 price, "high risk", empty evidence tables and
    // six placeholder market cards from an unpublished snapshot.
    if (pending) {
      body.innerHTML = renderPendingDetail(model);
      return;
    }

    // 2026-07-25: bring back the full multi-horizon reasoning chain.
    // Previously the panel short-circuited on side === NONE and
    // showed only a single stub card, which hid the execution plan
    // / decision audit / evidence stack / market operation / risk
    // panel / event watch from the user. The engine still produces
    // horizon views + evidence_trace + market_operation + risk_alerts
    // even when there is no direction, so we must surface those so
    // the user can see why the engine concluded there is no edge.
    const sections = [
      renderPeriodOpportunity(opportunity, model, helpers),
      renderTimeframeFocus(model, timeframe, helpers),
      renderEventWatch(model, helpers),
      renderSnapshotNote(model),
    ];

    // 2026-07-25: when the payload is degraded (cold cache / prewarm
    // pending / cross-horizon synthesis failed), prepend a high-contrast
    // "数据预热中" banner that surfaces what's missing and offers a
    // manual rebuild button. Without this, the 7 renderers below all
    // render their empty-state copy and the user reads them as
    // "system says nothing" instead of "system is still working".
    if (model.degraded) {
      sections.unshift(renderDegradedBanner(model));
    }

    body.innerHTML = sections.filter(Boolean).join("");
    for (const detail of body.querySelectorAll("details")) {
      const key = detail.querySelector("summary")?.textContent.trim();
      if (disclosures.has(key)) detail.open = disclosures.get(key);
    }

  }

  function showLoadError(err) {
    if (!panel.isConnected) return;
    setRefreshNote("策略暂不可读，系统将自动重读");
    if (!lastModel) {
      panel.querySelector("#strategy-detail-title").textContent = "策略暂不可读";
      panel.querySelector("#strategy-detail-body").innerHTML = '<div class="empty-state">策略暂不可读，系统将自动重读。</div>';
    }
  }

  // Close handler
  const close = () => {
    if (!panel.isConnected && !overlay.isConnected) return;
    automatic.stop();
    stopRefreshPoll();
    if (priceExpiryTimer !== null) clearTimeout(priceExpiryTimer);
    priceExpiryTimer = null;
    // 2026-10-11 (E9): the tracked-job poll must die with the panel too —
    // no orphan timers or requests after the drawer is dismissed (§九.2).
    jobController?.abort();
    if (refreshNoteTimer) clearTimeout(refreshNoteTimer);
    refreshNoteTimer = null;
    jobController = null;
    panel.classList.remove("is-open");
    overlay.classList.remove("is-visible");
    // Detach immediately after the close intent. The visual exit is brief,
    // but leaving a full-screen invisible overlay mounted blocks the next
    // matrix click during rapid research workflows.
    panel.remove();
    overlay.remove();
    layer?.destroy(); layer = null;
    document.removeEventListener("keydown", escHandler);
    document.removeEventListener("keydown", tabHandler);
    document.removeEventListener("pointerdown", outsidePointerHandler, true);
    if (dismissActiveDetailPanel === close) dismissActiveDetailPanel = null;
    if (onClose) onClose();
    if (focusOrigin?.isConnected) focusOrigin.focus({ preventScroll: true });
  };

  overlay.addEventListener("click", close);
  panel.querySelector("#strategy-detail-close")?.addEventListener("click", close);

  // The sidebar and topbar intentionally sit above the scrim. Capture the
  // pointer before their handlers run so every click outside the drawer
  // dismisses it without swallowing the user's intended navigation click.
  function outsidePointerHandler(event) {
    if (!isTopOverlay(panel)) return;
    if (!panel.contains(event.target)) close();
  }
  document.addEventListener("pointerdown", outsidePointerHandler, true);

  function escHandler(e) {
    if (!isTopOverlay(panel)) return;
    if (e.key === "Escape") close();
  }
  document.addEventListener("keydown", escHandler);
  dismissActiveDetailPanel = close;
  layer = registerOverlay({ element: panel, priority: LAYER.dialog, modal: true, close });

  const automatic = mountAutomaticRead(async ({signal}) => {
    if (!panel.isConnected) return;
    refreshAttempts = 0;
    const next = await loadStrategy(instrumentId, timeframe, {bypassCache:true, signal});
    if (signal.aborted || !panel.isConnected) return;
    if (modelKey(next) !== modelKey(lastModel)) applyModel(next);
    else { lastModel = next; scheduleRefreshPoll(); }
  }, {
    intervalMs: 45000,
    isBusy: () => initialReadPending || jobPollBusy || Boolean(refreshTimer),
    onError: () => suspendPrice("实时价格核验失败，暂停执行并等待更新。"),
  });
  // Load and render strategy
  loadStrategy(instrumentId, timeframe)
    .then((model) => {
      if (!panel.querySelector("#strategy-detail-body")?.isConnected) return;
      applyModel(model);
    })
    .catch((err) => {
      // 2026-08-11: AbortError means a new panel was opened before this
      // one finished — silently ignore, the new panel handles its own render.
      if (err?.name === "AbortError") return;
      showLoadError(err);
    }).finally(() => { initialReadPending = false; });

  return close;
}
