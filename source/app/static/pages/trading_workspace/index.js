import { referenceUrls, collectReferences } from "./reference_evidence.js?v=workspace-daily-sma-20261121";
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
import { declarePageDataState } from "../../core/shellHealth.js";
import { mountAutomaticRead } from "../../ui/automaticRead.js";
import { mountPriceChart } from "./chart.js?v=workspace-daily-sma-20261121";
import { mountEvidenceCharts } from "./evidence_charts.js?v=workspace-daily-sma-20261121";
import {
  DEFAULT_VIEW,
  WORKSPACE_VIEWS,
  availabilityLabel,
  formatUtc,
  parseWorkspaceUrlState,
  renderWorkspaceShell,
  resolveWorkspacePhase,
  resolveWorkspaceSelection,
  selectionFromUrlState,
  serializeWorkspaceUrlState,
  withOverlayPlans,
} from "./view.js?v=workspace-daily-sma-20261121";
import {
  budgetVersionOf,
  buildPlanPayload,
  buildPlanPreview,
  describePlanError,
  describePlanEligibility,
  initialPlanDraft,
  planIdempotencyKey,
  planReasonText,
  validateBudgetTotal,
  validatePlanDraft,
} from "./plan_controls.js";

/** 页面局部样式（模板未挂 link 时由本模块自注入；集成时可移入模板）。 */
export const WORKSPACE_STYLE_HREF = "/static/pages/trading_workspace/workspace.css?v=workspace-daily-sma-20261121";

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
  if (existing) {
    if (!existing.href.endsWith(WORKSPACE_STYLE_HREF)) existing.href = WORKSPACE_STYLE_HREF;
    return;
  }
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = WORKSPACE_STYLE_HREF;
  document.head.appendChild(link);
}

/** 真实工作区 API（P05.2）：只读已收盘行情组装，与 fixture 同形状。 */
export const WORKSPACE_API_PATH = "/api/v1/trading-workspace/opportunities";

/** U2 计划闭环端点根（保存/读回/预留/释放/预算声明都在它下面）。 */
export const PLANS_API_ROOT = "/api/v1/trading-workspace/plans";

/**
 * J1 信号记录与复盘端点根（C67 零手填复盘）。
 * 取下一条机会的留存判断 + 已落库追踪事实 + 只读重算。
 */
export const JUDGMENTS_API_ROOT = "/api/v1/trading-workspace/opportunities";

/** 单次读取的留存条数上限（与后端默认一致；不在这里无限翻页）。 */
export const JUDGMENTS_QUERY_LIMIT = 20;

/**
 * 构造判断端点地址（纯函数，便于静态断言与行为校验）。
 *
 * `opportunity_id` 是路径段，必须 encode：机会 id 里带冒号与竖线，不编码会被
 * 当成路径/协议分隔，请求会打到错误的路由上。
 */
export function buildJudgmentsApiUrl({ opportunityId, instrumentId, horizon, limit } = {}) {
  if (!opportunityId || !instrumentId) return "";
  const params = new URLSearchParams();
  params.set("instrument_id", String(instrumentId));
  if (horizon) params.set("horizon", String(horizon));
  params.set("limit", String(limit || JUDGMENTS_QUERY_LIMIT));
  return `${JUDGMENTS_API_ROOT}/${encodeURIComponent(String(opportunityId))}/judgments?${params.toString()}`;
}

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
  // 2026-11-20：后台节拍重读与用户可见的"正在刷新"是两件事。
  //
  // 自动重读每 5 分钟触发一次；此前 inflight=true 直接映射成 refreshing 相位，
  // 于是页面每轮都插一条 62px 的"正在读取新数据"横幅再撤掉，主图跟着上下跳
  // ~98px（实测 ready 与 refreshing 之间反复切换）。用户没有发起任何操作，却被
  // 提示"正在读取"，而且刚移上去的十字光标会随重排丢掉。
  //
  // quietRead 标记"本次取数是后台静默重读"：它照常更新载荷，但不改变可见相位。
  let quietRead = false;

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
      // begin() 总是先 abort 上一轮，所以这里重置是安全的：新一拍的意图
      // 由调用方立刻声明，迟到者拿不到这个布尔。
      quietRead = Boolean(meta && meta.quiet);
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
        // 后台静默重读：不改变可见相位（见 createWorkspaceRequestGate 注释）。
        quietRead,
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
    // 2026-11-19：错误面板要能说清是哪一类失败。带上具体 HTTP 状态码，
    // 避免统一的「接口返回异常」把 5xx（来源/服务暂不可用，可重试）与
    // 4xx（请求身份/能力问题，重试无效需换选择）混为一谈。
    failure.status = response ? response.status : null;
    failure.code = response ? `http_${response.status}` : "network";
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
 *
 * 必须带 ``market``：后端按市场解析各自的默认标的（映射表在服务端，
 * 前端不复制具体 id）。此前只传 instrument（或完全不传），传统市场页会
 * 用加密市场的默认标的探测，恒判「传统未接入」，于是四区全空。
 */
export async function loadWorkspaceCapabilities({ market, instrument, signal } = {}) {
  const params = new URLSearchParams();
  if (market) params.set("market", market);
  if (instrument) params.set("instrument_id", instrument);
  const query = params.toString() ? `?${params.toString()}` : "";
  try {
    const response = await fetch(`${WORKSPACE_VERSIONS_PATH}${query}`, {
      signal,
      cache: "no-store",
    });
    if (!response || !response.ok) return null;
    const payload = await response.json();
    if (!payload || typeof payload !== "object") return null;
    // 同时带回实例声明可选标的，供「未指定 instrument」时选市场内首个。
    return {
      ...(payload.capabilities || {}),
      instruments: payload.instruments || null,
      default_instrument_id: payload.instrument_id || null,
    };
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

const pendingLkgJobs = new Map();
const referenceCache = new Map();
const referenceTaskAttempts = new Map();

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
  const pendingJob = pendingLkgJobs.get(apiUrl);
  if (pendingJob) {
    const job = await loadContractPayload({
      apiUrl: `/api/v1/trading-workspace/opportunities/refresh/${encodeURIComponent(pendingJob)}`,
      signal,
    });
    if (["queued", "running"].includes(job.status)) {
      const pending = new Error("workspace refresh pending");
      pending.code = "refresh_pending";
      throw pending;
    }
    pendingLkgJobs.delete(apiUrl);
    if (job.status !== "success" || !job.snapshot_id) {
      const failed = new Error("workspace refresh failed");
      failed.code = job.error_code || "refresh_failed";
      throw failed;
    }
  }
  const contextUrl = apiUrl.replace("/opportunities?", "/context?");
  const urls = referenceUrls(instrument, horizon);
  const [main, context, analysis, structure, dailySma] = await Promise.allSettled([
    loadContractPayload({ apiUrl, signal }),
    loadContractPayload({ apiUrl: contextUrl, signal }),
    loadContractPayload({ apiUrl: urls.analysis, signal }),
    loadContractPayload({ apiUrl: urls.structure, signal }),
    // 非日线周期额外取一份**日线** bundle，只用于引用 SMA50/200（合同要求
    // 周／日 MA50/200 为日线 SMA）。日线周期自身不需要额外请求。
    urls.dailySma
      ? loadContractPayload({ apiUrl: urls.dailySma, signal })
      : Promise.resolve(null),
  ]);
  if (main.status === "rejected") throw main.reason;
  if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
  const payload = main.value;
  const referenceKey = `${market}|${instrument}|${horizon}|${product || ""}`;
  const references = collectReferences({ analysis, structure, dailySma }, {
    instrument, horizon, previous: referenceCache.get(referenceKey),
  });
  const tasks = await Promise.allSettled(Object.entries(references).map(async ([kind, ref]) => {
    if (!ref.taskKey) return;
    const job = await loadContractPayload({ apiUrl: `/api/v1/precompute/tasks/${encodeURIComponent(ref.taskKey)}`, signal });
    // 尝试计数按 (kind, taskKey) 记，**不含** selection 前缀：taskKey 本身已经
    // 编码了 instrument/timeframe/limit/version，是稳定的任务身份。此前键里还带
    // referenceKey（含 market|instrument|horizon|product），同一任务在不同选择路径
    // 下会被算成不同计数，上限永远达不到（2026-11-20 实测：90s 内 10 次请求，
    // 间隔稳定在 ~12s，从未收敛）。
    const attemptKey = `${kind}|${ref.taskKey}`;
    const attempts = (referenceTaskAttempts.get(attemptKey) || 0) + 1;
    if (["error", "failed", "missing"].includes(job.status)) {
      references[kind].state = ref.bundle && (kind === "analysis" || ref.bundle.snapshot) ? "stale" : "failed";
      referenceTaskAttempts.delete(attemptKey);
    } else if (["completed", "success"].includes(job.status)) {
      referenceTaskAttempts.delete(attemptKey);
    } else if (attempts > WORKSPACE_REFRESH_POLL_MAX) {
      // 轮询上限是**终态**：不再 set reference_pending，避免 automaticRead 被
      // 无限重试钉在 retryMs 节拍上（每次重试都会整体重渲染，主图跟着重建）。
      // 任务仍未完成时按已有旧结果展示，并如实标 stale。
      references[kind].state = ref.bundle && (kind === "analysis" || ref.bundle.snapshot) ? "stale" : "failed";
      referenceTaskAttempts.delete(attemptKey);
    } else {
      referenceTaskAttempts.set(attemptKey, attempts);
      payload.reference_pending = true;
    }
  }));
  if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
  if (tasks.some((task) => task.status === "rejected")) payload.reference_poll_failed = true;
  payload.references = references;
  if (referenceCache.size >= 16) referenceCache.clear();
  referenceCache.set(referenceKey, references);
  if (payload.refresh_job && ["queued", "running"].includes(payload.refresh_job.status)) {
    if (pendingLkgJobs.size >= 16) pendingLkgJobs.clear();
    pendingLkgJobs.set(apiUrl, payload.refresh_job.job_id);
  }
  if (context.status === "fulfilled") payload.context = context.value;
  else payload.context_error = true;
  return { payload, degraded: false, reason: null };
}

// 2026-11-21（Codex 复核 / ACCEPTANCE「返回后继续刚才的判断」）：
// 侧栏链接是 `href="/crypto"`，不带查询参数。用户从环境页点回工作区时，URL 里
// 没有 horizon/instrument，页面就回落到默认**周线**——刚才在看的日线判断丢了。
//
// 用**模块级记忆**而不是 sessionStorage：本模块在 SPA 切换中被复用（main.js 的
// loadPageModule 缓存），模块变量天然跨切页存活；同时避免与「计划发现不得依赖
// 会话缓存」的既有守卫冲突（那条守卫按全文扫描 sessionStorage，无法区分用途）。
let lastSelection = null;

function rememberedSelection() {
  return lastSelection && typeof lastSelection === "object" ? lastSelection : null;
}

function rememberSelection(urlState) {
  lastSelection = {
    pathname: window.location.pathname,
    horizon: urlState.horizon || null,
    instrument: urlState.instrument || null,
  };
}

function readUrlState() {
  const parsed = parseWorkspaceUrlState({
    pathname: window.location.pathname,
    search: window.location.search,
  });
  // 注意：``parseWorkspaceUrlState`` **总会**填上默认 horizon（周线），所以
  // 不能用它的返回值判断"URL 是否显式指定"。必须看查询串本身。
  const params = new URLSearchParams(window.location.search || "");
  const hasExplicit = Boolean(
    (params.get("horizon") || "").trim() || (params.get("instrument") || "").trim(),
  );
  if (hasExplicit) return parsed;
  const remembered = rememberedSelection();
  if (!remembered || remembered.pathname !== window.location.pathname) return parsed;
  return {
    ...parsed,
    horizon: remembered.horizon || parsed.horizon,
    instrument: remembered.instrument || parsed.instrument,
  };
}

function applyUrlState(urlState, { replace = true } = {}) {
  rememberSelection(urlState);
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

  // -------------------------------------------------------------------
  // U2 研究计划闭环运行期状态
  //
  // 全部是**页面局部**状态：计划草案、预览、已保存/预留结果与预算快照。
  // 与已发布载荷（gate）分开：读取刷新不会清掉用户正在填的草案，失败也不会
  // 让已读回的计划消失。金额一律保留后端返回的字符串，不转 float。
  // -------------------------------------------------------------------
  const planUi = {
    stage: "idle",
    draft: null,
    errors: [],
    preview: null,
    saved: null,
    budget: null,
    budgetVersion: "",
    notice: "",
    noticeTone: "info",
    // 本次提交的幂等键：同内容重复点击重放，不在服务端建第二条计划。
    idempotencyKey: "",
  };
  // 计划相关请求的 AbortController：离页/新提交时中断，避免迟到响应改状态。
  let planAbort = null;

  // -------------------------------------------------------------------
  // J1 信号记录与复盘运行期状态（C67 零手填复盘）
  //
  // 懒加载：只有用户点开「读取信号记录」才发请求，不在每次页面加载多打一次。
  // 与已发布载荷（gate）分开：切换标的后旧记录立即失效，不做跨标的复用
  // （G-U02：不同标的的追踪事实绝不能互相冒充）。
  // -------------------------------------------------------------------
  const judgmentUi = {
    stage: "idle",
    payload: null,
    error: null,
    notice: "",
    // 本次读取对应的 机会|标的|级别：渲染前用它核对记录是否仍属于当前选择。
    key: "",
  };
  let judgmentAbort = null;

  const judgmentContextFor = (selection) => {
    const row = selection && selection.activeRow;
    const instrumentId = selection && selection.instrument
      ? selection.instrument.instrument_id
      : null;
    const opportunityId = row && row.opportunity ? row.opportunity.opportunity_id : null;
    if (!opportunityId || !instrumentId) return null;
    return {
      opportunityId: String(opportunityId),
      instrumentId: String(instrumentId),
      horizon: selection.horizon || null,
      key: [selection.market || "", selection.horizon || "", instrumentId, String(opportunityId)].join("|"),
    };
  };

  const resetJudgmentUi = (notice = "") => {
    judgmentUi.stage = "idle";
    judgmentUi.payload = null;
    judgmentUi.error = null;
    judgmentUi.notice = notice;
    judgmentUi.key = "";
  };

  /** 判断读取的结构化失败：不抛裸 Error，翻译成业务文案后再写状态。 */
  const describeJudgmentError = (result) => {
    const code = result && result.code ? String(result.code) : "unknown";
    if (code === "network") {
      return { code, text: "网络不可达，未能读取信号记录。", empty: false };
    }
    const status = result && result.status;
    if (String(status) === "404") {
      // 404 = 该机会没有留存判断（含表不存在），不是读失败，也不该显示成错误。
      return {
        code: "judgment_not_found",
        text: "该机会还没有留存判断。",
        empty: true,
      };
    }
    if (String(status) === "403") {
      return { code, text: "当前账号没有读取信号记录的权限。", empty: false };
    }
    if (status && String(status).startsWith("5")) {
      return { code, text: "数据服务暂时不可用，稍后可重试读取。", empty: false };
    }
    return { code, text: "读取信号记录失败，稍后可重试。", empty: false };
  };

  const judgmentRequest = async (target, signal) => {
    let response;
    try {
      response = await fetch(target, { cache: "no-store", signal });
    } catch (error) {
      if (error && error.name === "AbortError") throw error;
      return { ok: false, status: null, payload: null, code: "network" };
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      if (error && error.name === "AbortError") throw error;
      payload = null;
    }
    if (!response.ok) {
      return {
        ok: false,
        status: response.status,
        payload,
        code: payload && payload.detail && payload.detail.code ? payload.detail.code : "http",
      };
    }
    return { ok: true, status: response.status, payload, code: "" };
  };
  // 主图交互句柄（P045：十字读值/缩放/平移/复位）。每次 render 重建，先销毁旧的，
  // 保证监听器不累积（G-U04：监听器成对、离页不留 handler）。
  let chartHandle = null;
  let evidenceHandle = null;
  // 用户手动保存/读回的计划：按 plan_id 叠加到载荷计划列表（只用于渲染）。
  let savedPlans = [];
  // 预算声明输入的展开状态（默认收起：多数用户先声明一次就够）。
  let budgetFormOpen = false;
  let budgetDraft = "";
  // 本会话已成功读回的 plan_id（按 机会|快照 归位）：页面重载后用它做一次
  // 只读回填。计划详情端点是 GET，回填不产生任何写入。
  const restoreAttempted = new Set();

  const resetPlanUi = () => {
    planUi.stage = "idle";
    planUi.draft = null;
    planUi.errors = [];
    planUi.preview = null;
    planUi.budget = null;
    planUi.budgetVersion = "";
    planUi.notice = "";
    planUi.noticeTone = "info";
    planUi.idempotencyKey = "";
  };

  /** 选择变化（标的/级别/机会）时重置草案与已读回计划：条件不再属于它。 */
  let planSelectionKey = "";

  /**
   * 计划请求：JSON 取数 + 结构化失败。
   *
   * 路径以 ``PLANS_API_ROOT`` 为基准拼接：``path`` 为空串表示集合本身
   * （保存），``"/<plan_id>"`` 表示单条计划。拼接必须去重斜杠——曾把
   * ``plans/`` 传到集合端点产生 307，再把 ``/plans`` 前缀叠成
   * ``/plans/plans/{id}`` 使读回恒 404。
   * 失败不抛裸 Error：把 status / detail 原样带出，由 describePlanError 翻译成
   * 业务文案（裸字符串会泄漏英文/内部措辞给用户）。
   */
  const planRequest = async (path, { method = "GET", body, signal } = {}) => {
    const suffix = path === undefined || path === null ? "" : String(path);
    const target = `${PLANS_API_ROOT}${suffix.startsWith("/") ? suffix : `/${suffix}`}`.replace(
      /\/{2,}/g,
      "/",
    );
    const init = { method, cache: "no-store", signal };
    if (body !== undefined) {
      init.headers = { "Content-Type": "application/json" };
      init.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(target, init);
    } catch (error) {
      if (error && error.name === "AbortError") throw error;
      return { ok: false, status: null, payload: null, code: "network" };
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      if (error && error.name === "AbortError") throw error;
      payload = null;
    }
    if (!response.ok) {
      return {
        ok: false,
        status: response.status,
        payload,
        code: payload && payload.detail && payload.detail.code ? payload.detail.code : "http",
      };
    }
    return { ok: true, status: response.status, payload, code: "" };
  };

  /** 计划动作期间的统一守卫：销毁/被新动作取代时不再改状态。 */
  const beginPlanOperation = () => {
    if (planAbort) planAbort.abort();
    planAbort = new AbortController();
    return planAbort.signal;
  };

  const isLivePlanOperation = (signal) =>
    !destroyed && planAbort !== null && planAbort.signal === signal && !signal.aborted;

  /** 把当前选择打包成计划上下文（身份 + 快照 + 已发布几何）。 */
  const planContextFor = (selection) => {
    const row = selection && selection.activeRow;
    if (!row) return null;
    const eligibility = describePlanEligibility(selection);
    return {
      instrumentId: selection.instrument ? selection.instrument.instrument_id : null,
      market: selection.market,
      horizon: selection.horizon,
      opportunityId: row.opportunity ? row.opportunity.opportunity_id : null,
      episodeId: row.opportunity ? row.opportunity.episode_id : null,
      snapshotId: eligibility.snapshotId,
      direction: eligibility.direction,
    };
  };

  /** 按 URL 选择取计划 scope（不依赖已发布机会：重载后也能列出已有计划）。 */
  const planScopeFor = (pathname, urlState) => {
    if (!urlState || !urlState.instrument || !urlState.horizon) return null;
    return {
      instrumentId: urlState.instrument,
      horizon: urlState.horizon,
      market: urlState.market || null,
    };
  };

  const planSignature = (context) =>
    context
      ? [context.market, context.horizon, context.instrumentId, context.opportunityId, context.snapshotId].join("|")
      : "";

  /** 读回计划（保存后必做：只信读回值，不信本地草案）。 */
  const readBackPlan = async (planId, signal) => {
    const result = await planRequest(`/${encodeURIComponent(planId)}`, { signal });
    if (!result.ok) {
      return { ok: false, error: describePlanError(result) };
    }
    return { ok: true, plan: result.payload };
  };

  /** 叠加已读回计划到载荷（按 plan_id 去重，新的在前）。 */
  const rememberSavedPlan = (plan) => {
    if (!plan || typeof plan !== "object" || !plan.plan_id) return;
    savedPlans = [plan, ...savedPlans.filter((item) => item && item.plan_id !== plan.plan_id)];
    if (savedPlans.length > 6) savedPlans = savedPlans.slice(0, 6);
  };

  // -------------------------------------------------------------------
  // 重载回填：按 scope 查计划列表，内容一律重新 GET
  //
  // 2026-11-19：后端已提供 GET /plans（按 instrument/horizon 列该 scope 的计划）。
  // 此前只能把**本会话**见过的 plan_id 存进 sessionStorage，重载后按 id 逐个回填，
  // 换标签页或换设备就看不到已有计划。现在改为：
  //   1) 按当前 scope 读列表（一次请求，不受会话限制）；
  //   2) 用摘要里的 plan_id 逐个 GET /plans/{id} 拿完整冻结条件（摘要不含价位）；
  //   3) 叠加到载荷计划列表后由 view.js 只读渲染。
  //
  // 四条边界：列表 200 + 空数组 = 该 scope 确实没有计划（不是错误，不重试、
  // 不显示 spinner）；total > plans.length 时说明还有更早计划未列出；读单个计划
  // 失败只丢弃该条，不编造；任何失败都不影响主流程。
  // -------------------------------------------------------------------
  const PLANS_API_ROOT = "/api/v1/trading-workspace/plans";
  let plansListInFlight = false;

  /** 按 scope 拉计划摘要列表；失败返回 null（调用方据此保持现状，不清空）。 */
  async function listPlansForScope({ instrumentId, horizon, market }, signal) {
    if (!instrumentId || !horizon) return null;
    const params = new URLSearchParams({
      instrument_id: String(instrumentId),
      horizon: String(horizon),
      limit: "20",
    });
    if (market) params.set("market", String(market));
    try {
      const response = await fetch(`${PLANS_API_ROOT}?${params.toString()}`, {
        signal,
        cache: "no-store",
      });
      if (!response || !response.ok) return null;
      const payload = await response.json();
      if (!payload || typeof payload !== "object") return null;
      const plans = Array.isArray(payload.plans) ? payload.plans : [];
      return { plans, total: Number.isFinite(payload.total) ? payload.total : plans.length };
    } catch (error) {
      if (error && error.name === "AbortError") throw error;
      return null;
    }
  }

  /**
   * 按当前 scope 列出计划并只读回填。
   *
   * 摘要不含价位/目标（那是单计划 GET 的内容），所以对每条摘要再 GET 一次拿完整
   * 冻结条件；单条失败只跳过该条。整轮只跑一次（plansListInFlight 防重入）。
   */
  const restoreSavedPlans = async (signal) => {
    if (plansListInFlight) return;
    const scope = planScopeFor(window.location.pathname, readUrlState());
    if (!scope) return;
    plansListInFlight = true;
    try {
      const listed = await listPlansForScope(scope, signal);
      if (destroyed || signal.aborted) return;
      if (!listed) return; // 读失败保持现状，不清空已展示的计划
      const moreCount = Math.max(0, listed.total - listed.plans.length);
      planUi.morePlans = moreCount;
      for (const summary of listed.plans) {
        if (destroyed || signal.aborted) break;
        const planId = summary && summary.plan_id ? String(summary.plan_id) : "";
        if (!planId || restoreAttempted.has(planId)) continue;
        restoreAttempted.add(planId);
        const result = await readBackPlan(planId, signal);
        if (destroyed || signal.aborted) break;
        if (!result.ok) continue;
        rememberSavedPlan(result.plan);
      }
      if (!destroyed && savedPlans.length) {
        planUi.budgetVersion = planUi.budgetVersion || budgetVersionOf(savedPlans[0]);
        render();
      }
    } finally {
      plansListInFlight = false;
    }
  };

  /** 把计划运行期状态附加到选择对象（view.js 只读消费，不关心从哪来）。 */
  const withPlanUi = (selection) => {
    if (!selection) return selection;
    const context = planContextFor(selection);
    const signature = planSignature(context);
    // 选择变了：草案、预览、已读回计划都不再属于当前机会，重置。
    if (signature !== planSelectionKey) {
      planSelectionKey = signature;
      if (planUi.stage !== "saving") resetPlanUi();
      planUi.draft = context && describePlanEligibility(selection).eligible
        ? initialPlanDraft(selection)
        : null;
    }
    const activePlan = selection.plan && typeof selection.plan === "object" ? selection.plan : null;
    // 已读回计划只在"属于当前机会"时接管右栏（旧快照计划仍展示，但由
    // view.js 的"绑定快照"行说明它不是当前快照）。
    if (activePlan && activePlan.plan_id && planUi.saved?.plan_id !== activePlan.plan_id) {
      planUi.saved = activePlan;
      if (planUi.stage === "idle") planUi.stage = "saved";
    }
    // J1：信号记录只属于"读取它时的那个机会"。选择一变，旧记录立即作废
    // （连正在进行的请求一起中断），绝不让上一标的的追踪事实留在页面上
    // （G-U02：跨标的串数据比空白更糟）。
    const judgmentContext = judgmentContextFor(selection);
    const judgmentKey = judgmentContext ? judgmentContext.key : "";
    if (judgmentUi.key && judgmentUi.key !== judgmentKey) {
      if (judgmentAbort) {
        judgmentAbort.abort();
        judgmentAbort = null;
      }
      resetJudgmentUi("选择已改变：信号记录需要重新读取。");
    }
    return {
      ...selection,
      planUi: { ...planUi, budgetFormOpen, budgetDraft },
      judgmentUi: {
        stage: judgmentUi.stage,
        payload: judgmentUi.payload,
        error: judgmentUi.error,
        notice: judgmentUi.notice,
      },
      planContext: context,
      judgmentContext,
    };
  };

  const render = () => {
    if (destroyed) return null;
    const state = gate.state;
    const urlState = readUrlState();
    const phase = resolveWorkspacePhase({
      hasPayload: state.hasPayload,
      refreshing: state.inflight,
      refreshFailed: !state.inflight && Boolean(state.failure),
      seeded: state.seeded && !state.inflight,
      // 静默重读不在界面上声称"正在刷新"：避免每轮插入再撤掉横幅造成重排。
      quiet: state.quietRead,
    });

    // 已展示的载荷用它**自己请求时**的 URL 状态解析（payloadMeta.urlState），
    // 不用此刻 URL 重解释旧数据：面板的 horizon/instrument/快照身份始终
    // 自洽（G-U02）。用户此刻的新选择只出现在横幅与 pending 标记里。
    const shownUrlState =
      state.payloadMeta && state.payloadMeta.urlState ? state.payloadMeta.urlState : urlState;
    const baseSelection = state.hasPayload
      ? resolveWorkspaceSelection(state.payload, shownUrlState)
      : selectionFromUrlState(urlState);
    // 用户手动保存的计划叠加到载荷（只影响渲染；网关里的已发布载荷不动）。
    const selectionWithPlans = state.hasPayload
      ? {
          ...baseSelection,
          ...(savedPlans.length
            ? (() => {
                const overlay = withOverlayPlans(
                  state.payload && Array.isArray(state.payload.plans) ? state.payload.plans : [],
                  savedPlans,
                );
                const resolved = resolveWorkspaceSelection(
                  { ...state.payload, plans: overlay },
                  shownUrlState,
                );
                return { plan: resolved.plan, activeRow: resolved.activeRow, opportunityRows: resolved.opportunityRows };
              })()
            : {}),
        }
      : baseSelection;
    const selection = withPlanUi(selectionWithPlans);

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

    // 主图交互（P045）：每次重渲染先销毁上一个句柄，再按当前 DOM 重新挂载。
    // 这样切级别/标的/刷新都不会累积监听器，离页由 teardown 统一清理。
    if (chartHandle) {
      chartHandle.destroy();
      chartHandle = null;
    }
    chartHandle = mountPriceChart(root);
    evidenceHandle?.destroy();
    evidenceHandle = mountEvidenceCharts(root);
    let status;
    if (phase === "ready") {
      // 2026-11-19（ACCEPTANCE §1）：顶栏状态不得与数据实际新鲜度矛盾。
      // 此前只读 publishedView.system_availability（那是「发布自身是否可用」），
      // 于是归档最后一根 K 线已滞后 21 天、载荷里 freshness.state=stale 且带
      // candle_stale 缺口时，顶栏仍写「已就绪」——正是被明确禁止的「数据过期却
      // 显示正常」。这里让归档新鲜度优先于发布可用性：数据旧了就如实说旧。
      const freshness = gate.state.payload ? gate.state.payload.freshness : null;
      const archiveStale = Boolean(freshness && freshness.state === "stale");
      status = degraded
        ? "示例数据（接口未就绪）"
        : archiveStale
          ? "行情已过期"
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
      // 顶栏是窄条，必须用人读的 UTC 文案；直接把 ``as_of`` 原样塞进去会
      // 露出 ``2026-11-18T12:38:13.519514Z`` 这种带微秒的机器串（E1 实测）。
      updatedAt: (() => {
        if (!state.hasPayload || !selection.publishedView) return "";
        return formatUtc(selection.publishedView.as_of) || "";
      })(),
    });
    focusAfterRender(root, focusSelector);
    focusSelector = null;
    return root;
  };

  /**
   * 读取一次工作区。返回 true=成功（含可见降级），false=失败。
   * 失败只记录原因，不清空已到达的载荷（LKG 保留）。
   */
  const load = async ({ signal: outerSignal, quiet = false } = {}) => {
    if (destroyed) return false;
    const urlState = readUrlState();
    const ticket = gate.begin({
      key: workspaceSelectionKey(urlState),
      urlState,
      // 后台节拍重读：已展示内容保持不变，界面不声称"正在刷新"。
      quiet: Boolean(quiet) && gate.state.hasPayload,
    });
    if (!ticket) return false;
    // 进入即渲染：冷态四区骨架 / 热态旧载荷 + 「正在读取新数据」。
    render();
    const signal = outerSignal ? AbortSignal.any([ticket.signal, outerSignal]) : ticket.signal;
    try {
      // 先探测能力：未就绪的视图直接降级，不发失败请求（避免 console 错误）。
      // 必须带 market：否则 /traditional 会用 crypto 的默认标的探测。
      const capabilities = await loadWorkspaceCapabilities({
        market: urlState.market,
        instrument: urlState.instrument,
        signal,
      });
      if (!gate.isCurrent(ticket)) return false;
      // 未指定标的时用实例声明的该市场默认标的（不在前端写死）。
      const effectiveInstrument =
        urlState.instrument ||
        (capabilities && capabilities.default_instrument_id) ||
        null;
      const loaded = await loadWorkspacePayload({
        pathname: window.location.pathname,
        horizon: urlState.horizon,
        instrument: effectiveInstrument,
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
        // 计数按**任务身份**记，不按 ticket.token：每次 automaticRead 重试都会
        // begin() 新票据（token 递增），拿 token 当键等于每轮归零，上限永远达不到
        // ——2026-11-20 实测：刷新回执场景 75s 内 8 次请求、间隔稳定 ~12s 不收敛，
        // 而每轮重试都会整体重渲染并重建主图。
        const attemptKey = `refresh|${loaded.payload.job_id}`;
        const attempts = (pollAttempts.get(attemptKey) || 0) + 1;
        pollAttempts.set(attemptKey, attempts);
        if (attempts > WORKSPACE_REFRESH_POLL_MAX) {
          pollAttempts.delete(attemptKey);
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
          pollAttempts.delete(attemptKey);
          // 成功立即绕过页面缓存重读并核新 snapshot（R2）。
          // 必须用 effectiveInstrument（可能是后端按市场给的默认标的）：
          // 用 urlState.instrument 会在未指定标的时传 null，后端回落到默认值，
          // 与请求身份不一致 对应 下面的 identity_mismatch 把成功结果当成失败。
          const fresh = await loadContractPayload({
            apiUrl:
              buildWorkspaceApiUrl({
                pathname: window.location.pathname,
                horizon: urlState.horizon,
                instrument: effectiveInstrument,
                product: urlState.product,
              }) + `&t=${Date.now()}`,
            signal,
          });
          if (!gate.isCurrent(ticket)) return false;
          if (fresh && fresh.snapshot_id) {
            fresh.context = loaded.payload.context;
            fresh.context_error = loaded.payload.context_error;
            fresh.references = loaded.payload.references;
            fresh.reference_pending = loaded.payload.reference_pending;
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
          pollAttempts.delete(attemptKey);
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
      }
      const mismatch = workspaceIdentityMismatch(loaded.payload, {
        market: urlState.market,
        horizon: urlState.horizon,
        // 未指定标的时以后端解析出的默认标的为准，否则回显的 instrument_id
        // 与请求里的 null 被判为不一致，成功载荷被丢弃。
        instrument: effectiveInstrument,
      });
      if (mismatch) {
        gate.fail(ticket, "identity_mismatch");
        render();
        return false;
      }
      if (!gate.succeed(ticket, loaded.payload)) return false;
      degraded = loaded.degraded;
      degradeReason = loaded.reason;
      // 2026-11-19（ACCEPTANCE §1）：把数据新鲜度同步给页脚，避免顶栏说
      // 「行情已过期」而底栏说「数据正常」。载荷带 freshness.state 时以它为准；
      // 归一化口径见 core/shellHealth.js 的 normalizePageDataState —— 工作区用
      // fresh/stale/unknown 词汇，页脚只有 ok/degraded/stale 三态，直接透传会让
      // "fresh" 落进清除分支，页面就绪而页脚报「数据状态未知」（2026-11-20 实测）。
      // unknown 不等于正常，也不清空既有声明：交给请求结果判定。
      declarePageDataState(
        degraded
          ? "degraded"
          : loaded.payload && loaded.payload.freshness
            ? loaded.payload.freshness.state
            : "ok",
      );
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
      const refreshJob = loaded.payload.refresh_job;
      // 只有**主发布**未完成才让 automaticRead 快进重试：它决定机会与关键位是否
      // 已换代。附属证据（技术指标 / 结构 bundle）的预热任务不影响主载荷可用性，
      // 缺数据时证据区已如实显示「更新中 · 上次分析」并用 stale 呈现。
      // 此前把 reference_pending 也算进来，于是一个长期 queued 的预计算任务会把
      // 整页钉在 retryMs 节拍上：实测每 ~12s 整体重渲染一次，主图被反复销毁重建，
      // 首次点击缩放与十字光标随之丢失。附属证据交给常规 5 分钟节拍追平即可。
      if (refreshJob && ["queued", "running"].includes(refreshJob.status)) {
        const pending = new Error("workspace refresh pending");
        pending.code = "refresh_pending";
        pending.jobId = refreshJob?.job_id || null;
        throw pending;
      }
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
      // R2：refresh_pending 不是失败——交出本次取数交 automaticRead 按 retryMs
      // 重试，不记 fail（否则 gate.failure 会把刷新回执渲染成错误）。
      //
      // 必须先把本次票据 cancel 掉：refresh_pending 不是终态，但本次请求已经结束。
      // 若留着 inflight=true，automaticRead 的 isBusy() 会永久为真，之后每一拍都
      // 直接被跳过 —— 页面就永远停在「数据准备中」（2026-11-18 实测的卡死根因）。
      // cancel() 只复位 inflight、不写 failure，正好符合「本次未完成、稍后重试」。
      if (error && error.code === "refresh_pending") {
        gate.cancel(ticket);
        render();
        throw error;
      }
      // 真实失败：页脚必须降级。本页取数走原生 fetch（需要读非 2xx 的
      // detail.code），不经过 core/api.js 的 dataQualityTracker，所以这里显式
      // 声明是页脚唯一的失败证据；否则同一会话早先成功过就永远显示「数据正常」。
      declarePageDataState("degraded");
      gate.fail(ticket, error && error.code ? error.code : "unknown");
      render();
      return false;
    }
  };

  // -------------------------------------------------------------------
  // U2 计划动作：预览 / 保存 / 读回 / 预留 / 释放 / 预算声明
  //
  // 每个动作都是"一次用户意图一次请求"，不排期、不自建 timer：请求中断由
  // planAbort 覆盖（离页/新动作），失败一律翻译成业务文案写进 planUi.notice。
  // -------------------------------------------------------------------

  /** 从当前 DOM 读回草案（用户可能在未提交前继续编辑）。 */
  const readDraftFromDom = (current) => {
    const draft = {
      ...(current && current.draft ? current.draft : {}),
      costs: { ...(current && current.draft && current.draft.costs ? current.draft.costs : {}) },
    };
    const fields = root.querySelectorAll("[data-ws-plan-field]");
    for (const input of fields) {
      const name = input.getAttribute("data-ws-plan-field");
      if (name) draft[name] = input.value;
    }
    const costs = root.querySelectorAll("[data-ws-plan-cost]");
    for (const input of costs) {
      const key = input.getAttribute("data-ws-plan-cost");
      if (key) draft.costs[key] = input.value;
    }
    return draft;
  };

  const selectionForPlan = () => {
    const state = gate.state;
    if (!state.hasPayload) return null;
    const shownUrlState =
      state.payloadMeta && state.payloadMeta.urlState ? state.payloadMeta.urlState : readUrlState();
    const base = resolveWorkspaceSelection(state.payload, shownUrlState);
    if (!savedPlans.length) return withPlanUi(base);
    const overlay = withOverlayPlans(
      state.payload && Array.isArray(state.payload.plans) ? state.payload.plans : [],
      savedPlans,
    );
    return withPlanUi(resolveWorkspaceSelection({ ...state.payload, plans: overlay }, shownUrlState));
  };

  // -------------------------------------------------------------------
  // J1 信号记录与复盘：一次用户意图一次只读请求
  //
  // 三条边界（与计划的 planAbort 同一风格，但独立的 controller）：
  //   1. 只有点开才请求（懒加载），进入页面不多打一次 judgments；
  //   2. 同一时刻只允许一个在途读取，新的点击先 abort 旧的（不排队）；
  //   3. 结果只在 controller 仍是最新且未 abort 时落地；离页由 teardown 中断。
  // 404 = 该机会没有留存判断，属于**空态**而非错误（不显示"读取失败"）。
  // -------------------------------------------------------------------
  const runJudgmentLoad = async () => {
    if (destroyed) return;
    const selection = selectionForPlan();
    const context = selection ? judgmentContextFor(selection) : null;
    if (!context) {
      judgmentUi.stage = "empty";
      judgmentUi.payload = null;
      judgmentUi.key = "";
      judgmentUi.error = {
        code: "no_opportunity",
        text: "当前标的与级别没有已发布机会，因此没有可复盘的判断。",
      };
      render();
      return;
    }
    if (judgmentAbort) judgmentAbort.abort();
    judgmentAbort = new AbortController();
    const signal = judgmentAbort.signal;
    judgmentUi.key = context.key;
    judgmentUi.stage = "loading";
    judgmentUi.payload = null;
    judgmentUi.error = null;
    judgmentUi.notice = "";
    render();
    try {
      const result = await judgmentRequest(buildJudgmentsApiUrl(context), signal);
      if (destroyed || signal.aborted) return;
      if (judgmentAbort === null || judgmentAbort.signal !== signal) return;
      if (!result.ok) {
        const described = describeJudgmentError(result);
        judgmentUi.payload = null;
        judgmentUi.error = { code: described.code, text: described.text };
        judgmentUi.stage = described.empty ? "empty" : "error";
        render();
        return;
      }
      judgmentUi.payload = result.payload && typeof result.payload === "object" ? result.payload : null;
      judgmentUi.error = null;
      judgmentUi.stage = judgmentUi.payload ? "ready" : "error";
      render();
    } catch (error) {
      if (destroyed) return;
      // 取消（切选择/离页/新读取取代旧读取）不是失败：不改状态。
      if (error && error.name === "AbortError") return;
      if (judgmentAbort === null || judgmentAbort.signal !== signal) return;
      judgmentUi.payload = null;
      judgmentUi.stage = "error";
      judgmentUi.error = { code: "unknown", text: "读取信号记录失败，稍后可重试。" };
      render();
    } finally {
      if (judgmentAbort && judgmentAbort.signal === signal) judgmentAbort = null;
    }
  };

  const runPlanPreview = () => {
    if (destroyed) return;
    const selection = selectionForPlan();
    if (!selection) return;
    const draft = readDraftFromDom({ draft: planUi.draft });
    const context = planContextFor(selection);
    const validation = validatePlanDraft(draft, { direction: context && context.direction });
    planUi.draft = draft;
    planUi.errors = validation.errors;
    if (!validation.ok) {
      planUi.stage = "form";
      planUi.preview = null;
      planUi.notice = "预览未通过：请按下列提示修正条件，服务端不会接受被静默调整的价位。";
      planUi.noticeTone = "danger";
      render();
      return;
    }
    planUi.preview = buildPlanPreview(draft, { direction: context.direction });
    planUi.stage = "preview";
    planUi.notice = "预览已生成：核对无误后保存。保存前不会写入任何记录。";
    planUi.noticeTone = "info";
    render();
  };

  const runPlanSave = async () => {
    if (destroyed) return;
    const selection = selectionForPlan();
    if (!selection) return;
    const context = planContextFor(selection);
    const draft = planUi.draft && planUi.preview ? planUi.draft : readDraftFromDom({ draft: planUi.draft });
    const validation = validatePlanDraft(draft, { direction: context && context.direction });
    if (!validation.ok) {
      planUi.draft = draft;
      planUi.errors = validation.errors;
      planUi.stage = "form";
      planUi.preview = null;
      planUi.notice = planReasonText("plan_geometry_required");
      planUi.noticeTone = "danger";
      render();
      return;
    }
    const body = buildPlanPayload(draft, context, {
      expectedBudgetVersion: planUi.budgetVersion,
    });
    // 幂等键只跟内容走：同条件重复点击重放原回执，不改金额也不会建两条。
    body.idempotency_key = planIdempotencyKey(body);
    planUi.idempotencyKey = body.idempotency_key;
    const signal = beginPlanOperation();
    planUi.stage = "saving";
    planUi.errors = [];
    planUi.notice = "正在保存计划…";
    planUi.noticeTone = "info";
    render();
    const result = await planRequest("", { method: "POST", body, signal });
    if (!isLivePlanOperation(signal)) return;
    if (!result.ok) {
      const described = describePlanError(result);
      planUi.errors = [
        {
          code: described.code,
          field: described.field,
          detailCode: described.detailCode,
          text: described.text,
        },
      ];
      planUi.stage = "preview";
      planUi.notice = described.text;
      planUi.noticeTone = "danger";
      render();
      return;
    }
    const created = result.payload || {};
    const planId = created.plan_id ? String(created.plan_id) : "";
    // 必须读回：界面只展示服务端实际冻结的值（而不是本地草案）。
    const readBack = planId
      ? await readBackPlan(planId, signal)
      : { ok: false, error: describePlanError({ code: "plan_not_found" }) };
    if (!isLivePlanOperation(signal)) return;
    if (!readBack.ok) {
      planUi.stage = "preview";
      planUi.notice = readBack.error.text;
      planUi.noticeTone = "danger";
      render();
      return;
    }
    planUi.saved = readBack.plan;
    planUi.budget = created.budget_after || planUi.budget;
    planUi.budgetVersion = budgetVersionOf(readBack.plan) || planUi.budgetVersion;
    planUi.errors = [];
    planUi.notice = created.replayed
      ? "同一条件已保存过：已读回原计划（未新建第二条）。"
      : "计划已保存并读回：冻结条件与预算口径与原提交一致。";
    planUi.noticeTone = "info";
    planUi.stage = "saved";
    rememberSavedPlan(readBack.plan);
    render();
  };

  const runPlanReserve = async () => {
    if (destroyed || !planUi.saved || !planUi.saved.plan_id) return;
    const signal = beginPlanOperation();
    planUi.stage = "reserving";
    planUi.notice = "正在预留研究预算…";
    planUi.noticeTone = "info";
    render();
    const result = await planRequest(
      `/${encodeURIComponent(String(planUi.saved.plan_id))}/reserve`,
      { method: "POST", body: planUi.budgetVersion ? { expected_budget_version: planUi.budgetVersion } : {}, signal },
    );
    if (!isLivePlanOperation(signal)) return;
    if (!result.ok) {
      const described = describePlanError(result);
      const extra = described.extra && typeof described.extra === "object" ? described.extra : {};
      let text = described.text;
      if (described.code === "plan_budget_exhausted" && extra.available_risk) {
        text = `${described.text} 当前可用风险额 ${extra.available_risk}，本次请求 ${extra.requested_risk || ""}。`;
      }
      planUi.notice = text;
      planUi.noticeTone = "danger";
      planUi.stage = "saved";
      if (extra.current_budget_version) planUi.budgetVersion = String(extra.current_budget_version);
      render();
      return;
    }
    const payload = result.payload || {};
    if (payload.budget_after) planUi.budget = payload.budget_after;
    planUi.budgetVersion = budgetVersionOf(payload) || planUi.budgetVersion;
    const next = await readBackPlan(String(payload.plan_id || planUi.saved.plan_id), signal);
    if (!isLivePlanOperation(signal)) return;
    if (next.ok) {
      planUi.saved = next.plan;
      rememberSavedPlan(next.plan);
    }
    planUi.notice = payload.replayed
      ? "该计划此前已预留：已按原预留事实重放，未重复占用预算。"
      : "已预留研究预算，预算占用见下方 budget_after。";
    planUi.noticeTone = "info";
    planUi.stage = "saved";
    render();
  };

  const runPlanRelease = async () => {
    if (destroyed || !planUi.saved || !planUi.saved.plan_id) return;
    const signal = beginPlanOperation();
    planUi.stage = "releasing";
    planUi.notice = "正在释放预留…";
    planUi.noticeTone = "info";
    render();
    const result = await planRequest(
      `/${encodeURIComponent(String(planUi.saved.plan_id))}/release`,
      { method: "POST", body: {}, signal },
    );
    if (!isLivePlanOperation(signal)) return;
    if (!result.ok) {
      const described = describePlanError(result);
      planUi.notice = described.text;
      planUi.noticeTone = "danger";
      planUi.stage = "saved";
      render();
      return;
    }
    const payload = result.payload || {};
    if (payload.budget_after) planUi.budget = payload.budget_after;
    planUi.budgetVersion = budgetVersionOf(payload) || planUi.budgetVersion;
    const next = await readBackPlan(String(payload.plan_id || planUi.saved.plan_id), signal);
    if (!isLivePlanOperation(signal)) return;
    if (next.ok) {
      planUi.saved = next.plan;
      rememberSavedPlan(next.plan);
    }
    planUi.notice = payload.replayed
      ? "该计划此前已释放：已重放原释放事实，未重复退还。"
      : "已释放预留，预算已按原预留额精确退回（见 budget_after）。";
    planUi.noticeTone = "info";
    planUi.stage = "saved";
    render();
  };

  /** 预算声明：预留的前置条件。总额来自用户输入，不猜默认值。 */
  const runPlanBudgetDeclare = async () => {
    if (destroyed) return;
    const selection = selectionForPlan();
    if (!selection) return;
    const context = planContextFor(selection);
    if (!context) return;
    const total = String(budgetDraft || "").trim();
    const totalCheck = validateBudgetTotal(total);
    if (!totalCheck.ok) {
      planUi.errors = [
        { code: "plan_budget_invalid", field: "total", detailCode: "plan_budget_invalid", text: totalCheck.text },
      ];
      planUi.notice = totalCheck.text;
      planUi.noticeTone = "danger";
      render();
      return;
    }
    const signal = beginPlanOperation();
    planUi.notice = "正在声明研究预算…";
    planUi.noticeTone = "info";
    planUi.stage = planUi.saved ? "saved" : "preview";
    render();
    const body = { horizon: context.horizon, market: context.market, total };
    if (planUi.budgetVersion) body.budget_version = planUi.budgetVersion;
    const result = await planRequest("/budget", { method: "POST", body, signal });
    if (!isLivePlanOperation(signal)) return;
    if (!result.ok) {
      const described = describePlanError(result);
      planUi.errors = [
        { code: described.code, field: "total", detailCode: described.detailCode, text: described.text },
      ];
      planUi.notice = described.text;
      planUi.noticeTone = "danger";
      planUi.stage = planUi.saved ? "saved" : "preview";
      render();
      return;
    }
    planUi.budget = result.payload || null;
    planUi.budgetVersion = budgetVersionOf(result.payload) || planUi.budgetVersion;
    budgetFormOpen = false;
    budgetDraft = "";
    planUi.errors = [];
    planUi.notice = "研究预算已声明：现在可以预留。总额变化不会改写已发生的预留事实。";
    planUi.noticeTone = "info";
    planUi.stage = planUi.saved ? "saved" : "preview";
    render();
  };

  const runPlanAction = (action) => {
    if (action === "preview") {
      runPlanPreview();
    } else if (action === "save") {
      void runPlanSave();
    } else if (action === "reserve") {
      void runPlanReserve();
    } else if (action === "release") {
      void runPlanRelease();
    } else if (action === "budget") {
      budgetFormOpen = true;
      render();
    } else if (action === "budget-submit") {
      void runPlanBudgetDeclare();
    } else if (action === "budget-cancel") {
      budgetFormOpen = false;
      render();
    }
  };

  /** 输入事件：只更新草案（不重渲染），避免每键一次 innerHTML 重建丢焦点。 */
  const onRootInput = (event) => {
    if (destroyed) return;
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (target.hasAttribute("data-ws-plan-field")) {
      const name = target.getAttribute("data-ws-plan-field");
      if (!planUi.draft) planUi.draft = initialPlanDraft(selectionForPlan() || {});
      planUi.draft[name] = target.value;
      // 编辑后旧预览失效：保存按钮只能基于最新一次的预览结果提交。
      if (planUi.stage === "preview") planUi.stage = "form";
      return;
    }
    if (target.hasAttribute("data-ws-plan-cost")) {
      const key = target.getAttribute("data-ws-plan-cost");
      if (!planUi.draft) planUi.draft = initialPlanDraft(selectionForPlan() || {});
      if (!planUi.draft.costs) planUi.draft.costs = {};
      planUi.draft.costs[key] = target.value;
      if (planUi.stage === "preview") planUi.stage = "form";
      return;
    }
    if (target.hasAttribute("data-ws-plan-budget-total")) {
      budgetDraft = target.value;
    }
  };

  const onRootClick = (event) => {
    if (destroyed) return;
    const target = event.target;
    if (!(target instanceof Element)) return;
    // J1 信号记录：先处理，它是页面局部只读操作，不触发工作区重读。
    const judgmentAction = target.closest("[data-ws-judgment-action]");
    if (judgmentAction) {
      if (judgmentAction.getAttribute("data-ws-judgment-action") === "load") {
        void runJudgmentLoad();
      }
      return;
    }
    // U2 计划动作优先：它们是页面局部操作，不触发重新取数。
    const planAction = target.closest("[data-ws-plan-action]");
    if (planAction) {
      runPlanAction(planAction.getAttribute("data-ws-plan-action"));
      return;
    }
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
    // 0) 清除本页对页脚数据状态的声明：陈旧与否属于本页的载荷，离页后
    // 不应继续影响其他页面的页脚。
    declarePageDataState(null);
    // 0b) 拆掉主图交互监听器（十字/缩放/拖拽/键盘），离页不留 handler。
    if (chartHandle) {
      chartHandle.destroy();
      chartHandle = null;
    }
    // 1) 中断在途请求并丢弃迟到响应（gate.abort 递增 token）。
    evidenceHandle?.destroy();
    evidenceHandle = null;
    gate.destroy();
    // 1b) 中断计划动作的在途请求（保存/预留/释放）：离页后不得再改状态。
    if (planAbort) {
      planAbort.abort();
      planAbort = null;
    }
    // 1c) 中断 J1 信号记录的只读读取：离页后不得再写状态。
    if (judgmentAbort) {
      judgmentAbort.abort();
      judgmentAbort = null;
    }
    // 2) 停后台轮询：automaticRead.stop() 清 timer 并摘除 visibility/online 监听。
    if (automaticRead) {
      automaticRead.stop();
      automaticRead = null;
    }
    // 3) 移除页面监听器与命令注册。
    root.removeEventListener("click", onRootClick);
    root.removeEventListener("input", onRootInput);
    root.removeEventListener("change", onRootInput);
    window.removeEventListener("popstate", onPopState);
    if (disposeCommand) {
      disposeCommand();
      disposeCommand = null;
    }
  };

  const root = render();
  root.addEventListener("click", onRootClick);
  // input/change 都挂：草案必须跟住用户输入，但只在提交时落网络。
  root.addEventListener("input", onRootInput);
  root.addEventListener("change", onRootInput);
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
      // 2026-11-18：首次 mount 的 refresh_pending 不能上抛成致命页。
      // 冷缺失时后端返回刷新任务回执，load() 会抛 refresh_pending 交重试；
      // 但 mount 里这个异常会一路冒到 main.js 的 renderFatalPageError，
      // 让「数据正在准备」变成整页「页面渲染失败」。首次 mount 只要求
      // 「已渲染出四区骨架」：pending 记作本轮未完成，由下面的跟进逻辑推进。
      let pending = false;
      try {
        await load();
      } catch (error) {
        if (!error || error.code !== "refresh_pending") throw error;
        pending = true;
      }
      if (destroyed) return;
      // 首屏必须主动跟进已排队的刷新任务：冷启动的发布任务通常几十秒完成，
      // 若只靠 5 分钟后台节拍，用户会在这段时间一直看到「数据准备中」。
      // 这里在页面可见时按 retryMs 节拍快进，直到拿到首个载荷或任务终态失败；
      // 拿不到就交回后台节拍，不快进无限重试。
      // 后台只读重读：发布快照按 K 线收盘更新，5 分钟节拍；隐藏页自动暂停。
      // R2：刷新任务回执抛 refresh_pending，automaticRead 按 retryMs 重试
      // （页面不自建 timer，G-U04）。
      automaticRead = mountAutomaticRead(
        // 后台节拍与首屏快进读都走静默路径：已展示内容不该因为一次后台重读
        // 而插入/撤掉横幅并重排（见 resolveWorkspacePhase 的 quiet 说明）。
        ({ signal }) => load({ signal, quiet: true }),
        {
          intervalMs: WORKSPACE_REFRESH_INTERVAL_MS,
          retryMs: WORKSPACE_REFRESH_RETRY_MS,
          maxRetryMs: WORKSPACE_REFRESH_RETRY_MAX_MS,
          isBusy: () => gate.state.inflight,
          onError: () => {},
        },
      );
      // 2026-11-18（E1 冷启动实测）：上面的「按 retryMs 快进」此前只有注释没有实现。
      // mountAutomaticRead 首次调度用的是 intervalMs（5 分钟），于是冷缺失（首屏
      // 拿到刷新任务回执、任务已排队）的页面会整整 5 分钟停在「数据准备中」——
      // 实测 60s 仍未离开 loading，而后台发布任务 13ms 就已完成。
      // 首屏已知有待跟进的任务（pending）时立刻按 retryMs 节拍起跑：
      // readNow() 归零本次调度（schedule(0)），之后失败按 retryMs 指数退避到
      // maxRetryMs，成功则回到 intervalMs 的后台节拍。
      if (pending) automaticRead.readNow();
      // 重载回填：按 scope 查计划列表再逐个只读 GET。失败静默（不编造计划），
      // 用独立 controller 以便离页时中断；不参与 automaticRead 的节拍。
      // 2026-11-19：不再依赖本会话 sessionStorage 缓存，换标签页也能看到已有计划。
      if (savedPlans.length === 0) {
        const restoreSignal = beginPlanOperation();
        void restoreSavedPlans(restoreSignal).catch(() => {});
      }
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
