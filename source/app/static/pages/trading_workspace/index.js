/**
 * 交易工作区入口（W2-C / P05.3：冷态、LKG、后台刷新、取消与快速切换）。
 *
 * 职责边界：
 * - 渲染与 URL 状态纯函数全部在 view.js（可被 Node 直接校验）；
 * - 本文件只做 DOM 装配、取数生命周期、LKG 状态机与历史记录接线。
 *
 * 取数接线（C71 发布读模型）：
 * - 渲染输入是 trading-workspace-contract-v1 的 payload，只读真实
 *   WORKSPACE_API_PATH（已发布快照只读 GET）。正式页禁止回退 fixture：
 *   能力未就绪/API 失败时抛缺口错误，由 gate 保留 LKG 并标注 stale，
 *   纯冷缺失渲染缺口与恢复动作（轮询后台刷新任务回执）。
 * - DEFAULT_CONTRACT_URL 仅保留为离线合同形状参考（静态测试/文档），
 *   生产取数路径不再调用。
 * - 后台任务回执（availability=refreshing + job_id）由 view 层渲染为
 *   「正在生成」缺口，自动轮询 /refresh-jobs（AbortController 随页取消）。
 *
 * 生命周期（G-U04 / G-P03）：
 * - renderPage 立即渲染稳定四区骨架（loading phase），mount() 发起取数；
 * - 切换标的/级别保留上一份成功载荷可见并标注旧，新数据到达后自动替换；
 * - 每次取数持有单调递增 token，晚到的响应/失败一律丢弃（旧响应覆盖新选择 0 次）；
 * - 后台按固定节奏只读重读（自动暂停于隐藏页），destroy() 一次回收：
 *   中断请求、停轮询、移除监听器与命令、取消合帧渲染。
 * - 本模块不自建页面计时器：轮询节拍由 ui/automaticRead.js 统一管理，
 *   便于一次性 stop()（离页后无遗留 timer）。
 *
 * URL 状态写入沿用 main.js 的 history.state 形状（pageId + href），
 * 使 SPA 路由的 popstate 守卫把查询参数变化识别为同页操作。
 */

import { setRoot, updatePageContext } from "../../core/dom.js";
import { mountAutomaticRead } from "../../ui/automaticRead.js";
import {
  DEFAULT_VIEW,
  WORKSPACE_VIEWS,
  availabilityLabel,
  parseWorkspaceUrlState,
  renderWorkspaceShell,
  resolveWorkspacePhase,
  resolveWorkspaceSelection,
  selectionFromUrlState,
  serializeWorkspaceUrlState,
} from "./view.js";

/** 页面局部样式（模板未挂 link 时由本模块自注入；集成时可移入模板）。 */
export const WORKSPACE_STYLE_HREF = "/static/pages/trading_workspace/workspace.css";

/** 合同 fixture 的默认取数地址（见文件头「取数接线」）。 */
export const DEFAULT_CONTRACT_URL = "/static/fixtures/trading_workspace/contract_v1_normal.json";

const STYLE_LINK_KEY = "trading_workspace/workspace.css";

/** 后台只读重读节拍：发布快照按 K 线收盘变化，5 分钟足够且不挤占首屏。 */
export const WORKSPACE_REFRESH_INTERVAL_MS = 300000;
/** 刷新任务轮询上限（次数，由 automaticRead retryMs 节拍驱动，不自建 timer）。 */
export const WORKSPACE_REFRESH_POLL_MAX = 20;
/** 刷新任务轮询节拍：后台任务通常秒级完成，3s 起步指数退避（上限 12s）。 */
export const WORKSPACE_REFRESH_RETRY_MS = 3000;
export const WORKSPACE_REFRESH_RETRY_MAX_MS = 12000;

function ensureWorkspaceStyles() {
  const existing = document.querySelector(`link[rel="stylesheet"][href*="${STYLE_LINK_KEY}"]`);
  if (existing) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = WORKSPACE_STYLE_HREF;
  document.head.appendChild(link);
}

/** 真实工作区 API（P05.2）：只读已收盘行情组装，与 fixture 同形状。 */
export const WORKSPACE_API_PATH = "/api/v1/trading-workspace/opportunities";

/**
 * 构造工作区 API 地址（纯函数，便于测试断言）。
 * 市场由路径区分：/crypto 得 crypto，/traditional 得 traditional。
 */
export function buildWorkspaceApiUrl({ pathname, horizon, instrument, product } = {}) {
  const market = String(pathname || "").includes("traditional") ? "traditional" : "crypto";
  const params = new URLSearchParams();
  params.set("market", market);
  if (horizon) params.set("horizon", horizon);
  if (instrument) params.set("instrument_id", instrument);
  if (product) params.set("product", product);
  return `${WORKSPACE_API_PATH}?${params.toString()}`;
}

/**
 * 选择身份键：market|horizon|instrument|product。
 * 用于判断「当前展示的载荷是否属于用户此刻的选择」——键不同即视为旧结果。
 */
export function workspaceSelectionKey(urlState = {}) {
  return [
    urlState.market || "",
    urlState.horizon || "",
    urlState.instrument || "",
    urlState.product || "",
  ].join("|");
}

/**
 * 响应身份自检（G-U02）：真实 API 会回显 market/horizon/instrument_id。
 * 回显字段与请求不一致时返回冲突字段名，调用方必须丢弃该响应，
 * 绝不让旧响应覆盖新选择。fixture 无回显字段时返回 null（不做伪校验）。
 */
export function workspaceIdentityMismatch(payload, { market, horizon, instrument } = {}) {
  if (!payload || typeof payload !== "object") return null;
  if (payload.market && market && payload.market !== market) return "market";
  if (payload.horizon && horizon && payload.horizon !== horizon) return "horizon";
  if (payload.instrument_id && instrument && payload.instrument_id !== instrument) {
    return "instrument";
  }
  return null;
}

/**
 * 取数协调器（与 DOM 无关，Node 可直接行为校验）。
 *
 * 三个不变量：
 *   1. begin() 递增单调 token 并 abort 上一个在途请求（快速切换不排队）；
 *   2. succeed()/fail() 只在 ticket 仍是最新时生效——迟到的响应与失败都被丢弃；
 *   3. fail() **绝不**清空 payload：失败只记录原因，旧结果保持可读（LKG）。
 */
export function createWorkspaceRequestGate() {
  let token = 0;
  let controller = null;
  let payload = null;
  let payloadKey = null;
  let payloadMeta = null;
  let inflight = false;
  let failure = null;
  let seeded = false;
  let destroyed = false;

  const isCurrent = (ticket) =>
    !destroyed && Boolean(ticket) && ticket.token === token && !ticket.signal.aborted;

  const abort = () => {
    if (controller) {
      controller.abort();
      controller = null;
    }
    // token 前进让「已经 resolve、续体还在队列里」的响应同样失效。
    token += 1;
    inflight = false;
  };

  return {
    begin(meta) {
      if (destroyed) return null;
      abort();
      controller = new AbortController();
      inflight = true;
      failure = null;
      return {
        token,
        signal: controller.signal,
        key: (meta && meta.key) || "",
        meta: meta || null,
      };
    },
    isCurrent,
    /** 用同一会话上一份已验证载荷预热（离页重开不空白）；它一律算旧。 */
    seed(entry) {
      if (destroyed || !entry || !entry.payload) return false;
      payload = entry.payload;
      payloadKey = entry.key || null;
      payloadMeta = entry.meta || null;
      seeded = true;
      failure = null;
      return true;
    },
    succeed(ticket, nextPayload) {
      if (!isCurrent(ticket)) return false;
      payload = nextPayload;
      payloadKey = ticket.key;
      payloadMeta = ticket.meta;
      inflight = false;
      failure = null;
      seeded = false;
      controller = null;
      return true;
    },
    fail(ticket, reason) {
      if (!isCurrent(ticket)) return false;
      inflight = false;
      failure = { reason: reason ? String(reason) : "unknown" };
      controller = null;
      return true;
    },
    /**
     * 取消（暂停读、离页、宿主中断）：只是结束本次取数，不记录失败。
     * 必须把 inflight 复位，否则 isBusy() 会一直为 true，后台节拍被永久抑制。
     */
    cancel(ticket) {
      if (!isCurrent(ticket)) return false;
      inflight = false;
      controller = null;
      return true;
    },
    abort,
    destroy() {
      destroyed = true;
      abort();
      payload = null;
      payloadKey = null;
      payloadMeta = null;
      failure = null;
      seeded = false;
    },
    get state() {
      return {
        payload,
        payloadKey,
        payloadMeta,
        inflight,
        failure,
        seeded,
        hasPayload: Boolean(payload),
      };
    },
  };
}

/**
 * 取合同 payload。只读真实 API（C71：正式页禁止回退 fixture）。
 * 失败抛出带 code 的错误：network / http / payload，不携带内部 URL 或异常栈。
 * 纯冷缺失由调用方按缺口渲染（LKG 由 gate 保留，见 fail() 不清空 payload）。
 */
export async function loadContractPayload({ url, signal, apiUrl } = {}) {
  const target = apiUrl || url || WORKSPACE_API_PATH;
  let response;
  try {
    response = await fetch(target, { signal, cache: "no-store" });
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    const failure = new Error("contract fetch failed");
    failure.code = "network";
    throw failure;
  }
  if (!response || !response.ok) {
    const failure = new Error("contract fetch not ok");
    failure.code = "http";
    failure.status = response ? response.status : null;
    throw failure;
  }
  let payload;
  try {
    payload = await response.json();
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    const failure = new Error("contract payload invalid");
    failure.code = "payload";
    throw failure;
  }
  payload.__source = "api";
  return payload;
}

/**
 * 只读真实 API（C71：正式页能力缺失/API 失败禁止回退 fixture）。
 * 返回 { payload, degraded: false }；失败直接抛出，由调用方按 LKG/缺口渲染：
 * 有 LKG 保留旧结果并标注 stale，纯冷缺失显示缺口与恢复动作。
 */
export const WORKSPACE_VERSIONS_PATH = "/api/v1/trading-workspace/versions";

/**
 * 查能力清单（先探测再请求，避免用 409 探测污染 console）。
 * 探测本身失败也返回 null——由调用方按「未就绪」降级。
 */
export async function loadWorkspaceCapabilities({ instrument, signal } = {}) {
  const query = instrument ? `?instrument_id=${encodeURIComponent(instrument)}` : "";
  try {
    const response = await fetch(`${WORKSPACE_VERSIONS_PATH}${query}`, {
      signal,
      cache: "no-store",
    });
    if (!response || !response.ok) return null;
    const payload = await response.json();
    return payload && typeof payload === "object" ? payload.capabilities || null : null;
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    return null;
  }
}

function capabilityReady(capabilities, market, horizon) {
  if (!capabilities) return false;
  const branch = capabilities[market];
  if (!branch || branch[horizon] !== true) return false;
  return true;
}

export async function loadWorkspacePayload({
  pathname,
  horizon,
  instrument,
  product,
  signal,
  capabilities,
} = {}) {
  const market = String(pathname || "").includes("traditional") ? "traditional" : "crypto";
  // 能力未就绪时不发机会请求：直接抛缺口错误，由调用方渲染缺口与恢复动作。
  // C71：不得降级到 fixture 示例。
  if (!capabilityReady(capabilities, market, horizon)) {
    const branch = capabilities ? capabilities[market] : null;
    const reason = (branch && branch.reason) || "workspace_capability_unavailable";
    const failure = new Error("workspace capability unavailable");
    failure.code = reason;
    throw failure;
  }
  const apiUrl = buildWorkspaceApiUrl({ pathname, horizon, instrument, product });
  const payload = await loadContractPayload({ apiUrl, signal });
  return { payload, degraded: false, reason: null };
}

function readUrlState() {
  return parseWorkspaceUrlState({
    pathname: window.location.pathname,
    search: window.location.search,
  });
}

function buildHistoryState(targetHref, replace) {
  const state = {
    ...(window.history.state || {}),
    pageId: document.body.dataset.page || undefined,
    href: targetHref,
  };
  if (replace) window.history.replaceState(state, "", targetHref);
  else window.history.pushState(state, "", targetHref);
}

function applyUrlState(urlState, { replace = true } = {}) {
  const query = serializeWorkspaceUrlState({
    horizon: urlState.horizon,
    instrument: urlState.instrument,
    product: urlState.product,
  });
  const targetHref = `${window.location.pathname}${query}${window.location.hash}`;
  if (targetHref === `${window.location.pathname}${window.location.search}${window.location.hash}`) {
    return;
  }
  buildHistoryState(targetHref, replace);
}

function horizonLabelOf(horizon) {
  const view = WORKSPACE_VIEWS.find((item) => item.horizon === horizon);
  return view ? view.label : horizon || DEFAULT_VIEW.horizon;
}

function focusAfterRender(root, selector) {
  if (!selector) return;
  const target = root.querySelector(selector);
  if (target && typeof target.focus === "function") target.focus();
}

function selectorForButton(button) {
  if (!(button instanceof Element)) return null;
  const instrument = button.getAttribute("data-ws-instrument");
  if (instrument) {
    return `[data-ws-instrument="${CSS.escape(instrument)}"]`;
  }
  const opportunity = button.getAttribute("data-ws-opportunity");
  if (opportunity) {
    return `[data-ws-opportunity="${CSS.escape(opportunity)}"]`;
  }
  const horizon = button.getAttribute("data-ws-horizon");
  if (horizon) {
    return `[data-ws-horizon="${CSS.escape(horizon)}"]`;
  }
  return null;
}

/** 相位到顶栏状态词的映射（只描述数据阶段，不描述市场方向）。 */
const PHASE_STATUS_TEXT = {
  loading: "数据准备中",
  refreshing: "读取中（保留上次结果）",
  stale: "刷新未完成（保留上次结果）",
  error: "数据源暂不可用",
};

/**
 * 会话级 LKG：离页再回来（或宿主中断重开）时用上一份已验证载荷预热，
 * 页面立即有可读内容，随后后台刷新替换。只活在当前 document 生命周期内：
 * 整页刷新后模块重载即清空（冷启动仍然走骨架，不假装有缓存）。
 */
let sessionLastGood = null;

// R2 轮询计数：ticket.token 到已抛 refresh_pending 次数的映射（超上限 gate.fail）。
// 票据失效（切选择/abort）时条目随 ticket 一起失效，不泄漏。
const pollAttempts = new Map();

export async function renderPage({ commands } = {}) {
  ensureWorkspaceStyles();

  let destroyed = false;
  const gate = createWorkspaceRequestGate();
  // 会话级 LKG 预热：离页重开立即有可读旧结果，随后后台刷新替换（G-S03）。
  // 降级标志随 LKG 一起恢复：父级示例数据不能在重开时被冒充成真实行情。
  gate.seed(sessionLastGood);
  let degraded = Boolean(sessionLastGood && sessionLastGood.degraded);
  let degradeReason = sessionLastGood ? sessionLastGood.degradeReason || null : null;
  let focusSelector = null;
  let automaticRead = null;
  let disposeCommand = null;

  const render = () => {
    if (destroyed) return null;
    const state = gate.state;
    const urlState = readUrlState();
    const phase = resolveWorkspacePhase({
      hasPayload: state.hasPayload,
      refreshing: state.inflight,
      refreshFailed: !state.inflight && Boolean(state.failure),
      seeded: state.seeded && !state.inflight,
    });

    // 已展示的载荷用它**自己请求时**的 URL 状态解析（payloadMeta.urlState），
    // 不用此刻 URL 重解释旧数据：面板的 horizon/instrument/快照身份始终
    // 自洽（G-U02）。用户此刻的新选择只出现在横幅与 pending 标记里。
    const shownUrlState =
      state.payloadMeta && state.payloadMeta.urlState ? state.payloadMeta.urlState : urlState;
    const selection = state.hasPayload
      ? resolveWorkspaceSelection(state.payload, shownUrlState)
      : selectionFromUrlState(urlState);

    const root = setRoot(
      renderWorkspaceShell(state.payload, selection, {
        phase,
        degraded,
        degradeReason,
        failureReason: state.failure ? state.failure.reason : "",
        requested: {
          market: urlState.market,
          horizon: urlState.horizon,
          instrument: urlState.instrument,
          product: urlState.product,
        },
      }),
      { layout: "workspace" },
    );

    let status;
    if (phase === "ready") {
      status = degraded
        ? "示例数据（接口未就绪）"
        : selection.publishedView
          ? availabilityLabel(selection.publishedView.system_availability)
          : "未发布";
    } else {
      status = PHASE_STATUS_TEXT[phase] || "数据准备中";
    }
    updatePageContext({
      instrument: selection.instrument ? selection.instrument.instrument_id : "",
      timeframe: horizonLabelOf(selection.horizon),
      status,
      // LKG 相位显示的是旧快照：这里给出它自己的事实时刻，不冒充当前时间。
      updatedAt:
        state.hasPayload && selection.publishedView && selection.publishedView.as_of
          ? selection.publishedView.as_of
          : "",
    });
    focusAfterRender(root, focusSelector);
    focusSelector = null;
    return root;
  };

  /**
   * 读取一次工作区。返回 true=成功（含可见降级），false=失败。
   * 失败只记录原因，不清空已到达的载荷（LKG 保留）。
   */
  const load = async ({ signal: outerSignal } = {}) => {
    if (destroyed) return false;
    const urlState = readUrlState();
    const ticket = gate.begin({ key: workspaceSelectionKey(urlState), urlState });
    if (!ticket) return false;
    // 进入即渲染：冷态四区骨架 / 热态旧载荷 + 「正在读取新数据」。
    render();
    const signal = outerSignal ? AbortSignal.any([ticket.signal, outerSignal]) : ticket.signal;
    try {
      // 先探测能力：未就绪的视图直接降级，不发失败请求（避免 console 错误）。
      const capabilities = await loadWorkspaceCapabilities({
        instrument: urlState.instrument,
        signal,
      });
      if (!gate.isCurrent(ticket)) return false;
      const loaded = await loadWorkspacePayload({
        pathname: window.location.pathname,
        horizon: urlState.horizon,
        instrument: urlState.instrument,
        product: urlState.product,
        signal,
        capabilities,
        // C71：失败直接抛出，由 gate.fail 记录原因并保留 LKG；
        // 不得用示例合同顶替可核验结果，也不得用旧示例冒充真实行情。
      });
      if (!gate.isCurrent(ticket)) return false;
      // R2：刷新回执不是 LKG——不得 succeed，不得写入 sessionLastGood。
      // 查公开任务端点终态（R2 错接修复：读 tw_refresh_job，不读内存服务）：
      // success 则重读 GET 拿新发布（bypass 页面缓存）；failed 则业务原因 fail；
      // queued/running 则抛 refresh_pending 交 automaticRead 按 retryMs 重试。
      // 同一 ticket 超过上限则 gate.fail 终局。离页 abort 由 signal 传播取消。
      if (
        loaded.payload &&
        loaded.payload.availability === "refreshing" &&
        loaded.payload.job_id
      ) {
        const attempts = (pollAttempts.get(ticket.token) || 0) + 1;
        pollAttempts.set(ticket.token, attempts);
        if (attempts > WORKSPACE_REFRESH_POLL_MAX) {
          pollAttempts.delete(ticket.token);
          gate.fail(ticket, "refresh_timeout");
          render();
          return false;
        }
        render();
        let job = null;
        try {
          const response = await fetch(
            `/api/v1/trading-workspace/opportunities/refresh/${encodeURIComponent(loaded.payload.job_id)}`,
            { signal, cache: "no-store" }
          );
          if (response && response.ok) job = await response.json();
        } catch (error) {
          if (error && error.name === "AbortError") throw error;
          // 任务查询失败不判终局：抛 pending 等下一轮重试。
        }
        if (!gate.isCurrent(ticket)) return false;
        if (job && job.status === "success" && job.snapshot_id) {
          pollAttempts.delete(ticket.token);
          // 成功立即绕过页面缓存重读并核新 snapshot（R2）。
          const fresh = await loadContractPayload({
            apiUrl:
              buildWorkspaceApiUrl({
                pathname: window.location.pathname,
                horizon: urlState.horizon,
                instrument: urlState.instrument,
                product: urlState.product,
              }) + `&t=${Date.now()}`,
            signal,
          });
          if (!gate.isCurrent(ticket)) return false;
          if (fresh && fresh.snapshot_id) {
            loaded.payload = fresh;
            loaded.degraded = false;
            loaded.reason = null;
          } else {
            const pending = new Error("workspace refresh pending");
            pending.code = "refresh_pending";
            pending.jobId = loaded.payload.job_id;
            throw pending;
          }
        } else if (job && (job.status === "failed" || job.status === "error")) {
          pollAttempts.delete(ticket.token);
          gate.fail(ticket, job.error_code || "refresh_failed");
          render();
          return false;
        } else {
          render();
          const pending = new Error("workspace refresh pending");
          pending.code = "refresh_pending";
          pending.jobId = loaded.payload.job_id;
          throw pending;
        }
      } else {
        pollAttempts.delete(ticket.token);
      }
      const mismatch = workspaceIdentityMismatch(loaded.payload, {
        market: urlState.market,
        horizon: urlState.horizon,
        instrument: urlState.instrument,
      });
      if (mismatch) {
        gate.fail(ticket, "identity_mismatch");
        render();
        return false;
      }
      if (!gate.succeed(ticket, loaded.payload)) return false;
      degraded = loaded.degraded;
      degradeReason = loaded.reason;
      // 载荷与它自己的选择一起落到会话 LKG：后续渲染与离页重开都不需要
      // 「此刻 URL 是什么」就能保持身份自洽（G-U02）。
      const resolved = resolveWorkspaceSelection(loaded.payload, urlState);
      sessionLastGood = {
        payload: loaded.payload,
        key: ticket.key,
        // 与 begin() 的 meta 同形状（{ urlState }），预热后渲染口径完全一致。
        meta: { urlState },
        degraded: loaded.degraded,
        degradeReason: loaded.reason,
      };
      // 首次拿到数据后把默认选择写回 URL（replace，不制造历史项），刷新即可恢复。
      applyUrlState(
        {
          horizon: resolved.horizon,
          instrument: resolved.instrument ? resolved.instrument.instrument_id : null,
          product: resolved.product,
        },
        { replace: true },
      );
      if (destroyed) return false;
      render();
      return true;
    } catch (error) {
      if (destroyed) return false;
      const aborted =
        signal.aborted || (error && (error.name === "AbortError" || error.name === "TimeoutError"));
      if (aborted) {
        // 外signal 取消（隐藏页暂停/宿主中断）不是失败：只结束本次取数，
        // 并复位 inflight，否则后台节拍会被 isBusy() 永久抑制。
        // 若已有更新的请求，cancel 会被 token 校验拒绝（不动新请求状态）。
        if (gate.cancel(ticket)) render();
        return false;
      }
      // 迟到的失败同样不得改写当前状态（用户已经切到别的选择）。
      if (!gate.isCurrent(ticket)) return false;
      // R2：refresh_pending 不是失败——直接抛出交 automaticRead 按 retryMs 重试，
      // 不记 fail（否则 gate.failure 会把刷新回执渲染成错误）。
      if (error && error.code === "refresh_pending") throw error;
      gate.fail(ticket, error && error.code ? error.code : "unknown");
      render();
      return false;
    }
  };

  const onRootClick = (event) => {
    if (destroyed) return;
    const target = event.target;
    if (!(target instanceof Element)) return;
    const button = target.closest(
      "[data-ws-horizon], [data-ws-instrument], [data-ws-opportunity], [data-ws-retry]",
    );
    if (!button) return;
    focusSelector = selectorForButton(button);
    if (button.hasAttribute("data-ws-retry")) {
      void load();
      return;
    }
    const urlState = readUrlState();
    if (button.hasAttribute("data-ws-instrument")) {
      urlState.instrument = button.getAttribute("data-ws-instrument");
      urlState.product = button.getAttribute("data-ws-product") || urlState.product;
    } else if (button.hasAttribute("data-ws-opportunity")) {
      const opportunityId = button.getAttribute("data-ws-opportunity");
      const current = gate.state.payload;
      const row = (current ? resolveWorkspaceSelection(current, readUrlState()).opportunityRows : []).find(
        (item) => item.opportunity && item.opportunity.opportunity_id === opportunityId,
      );
      if (row) {
        urlState.horizon = row.opportunity.primary_horizon || urlState.horizon;
        if (row.instrumentId) {
          // 执行产品身份以登记为准（G-D01）：计划只带执行标的，产品沿用该标的身份。
          urlState.instrument = row.instrumentId;
          const matched = (current.instruments || []).find(
            (item) => item.instrument_id === row.instrumentId,
          );
          if (matched) urlState.product = matched.product;
        }
      }
    } else if (button.hasAttribute("data-ws-horizon")) {
      urlState.horizon = button.getAttribute("data-ws-horizon");
    }
    // 级别回落说明只在解析阶段产生一次，重选后按新状态重新解析。
    applyUrlState(urlState, { replace: false });
    // 不在这里同步重渲染：load() 立即渲染旧载荷 + 刷新标注，避免一次
    // 「新选择 × 旧载荷」的错误配对闪屏（G-U02）。
    void load();
  };

  const onPopState = () => {
    if (destroyed) return;
    // 前进/后退改变了 horizon/instrument，必须按新选择重读（载荷按选择取数）。
    void load();
  };

  const teardown = () => {
    if (destroyed) return;
    destroyed = true;
    // 1) 中断在途请求并丢弃迟到响应（gate.abort 递增 token）。
    gate.destroy();
    // 2) 停后台轮询：automaticRead.stop() 清 timer 并摘除 visibility/online 监听。
    if (automaticRead) {
      automaticRead.stop();
      automaticRead = null;
    }
    // 3) 移除页面监听器与命令注册。
    root.removeEventListener("click", onRootClick);
    window.removeEventListener("popstate", onPopState);
    if (disposeCommand) {
      disposeCommand();
      disposeCommand = null;
    }
  };

  const root = render();
  root.addEventListener("click", onRootClick);
  window.addEventListener("popstate", onPopState);

  disposeCommand = commands?.register({
    id: "workspace:refresh",
    label: "刷新工作区数据",
    run: async () => {
      await load();
    },
  }) || null;

  return {
    mount: async () => {
      await load();
      if (destroyed) return;
      // 后台只读重读：发布快照按 K 线收盘更新，5 分钟节拍；隐藏页自动暂停。
      // R2：刷新任务回执抛 refresh_pending，automaticRead 按 retryMs 重试
      // （页面不自建 timer，G-U04）。
      automaticRead = mountAutomaticRead(
        ({ signal }) => load({ signal }),
        {
          intervalMs: WORKSPACE_REFRESH_INTERVAL_MS,
          retryMs: WORKSPACE_REFRESH_RETRY_MS,
          maxRetryMs: WORKSPACE_REFRESH_RETRY_MAX_MS,
          isBusy: () => gate.state.inflight,
          onError: () => {},
        },
      );
    },
    unmount: async () => {
      teardown();
    },
    /** 与 unmount 等价的显式销毁入口（离页/宿主回收时调用）。 */
    destroy: teardown,
    pause: async () => {
      automaticRead?.pause();
    },
    resume: async () => {
      automaticRead?.resume();
    },
  };
}
