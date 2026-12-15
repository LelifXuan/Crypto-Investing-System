import { referenceUrls, collectReferences, hasPublishedChart } from "./reference_evidence.js?v=workspace-gate-20261213";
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
 *   失败时只保留内部记录。用户界面等待新发布，自动处理刷新任务回执。
 * - DEFAULT_CONTRACT_URL 仅保留为离线合同形状参考（静态测试/文档），
 *   生产取数路径不再调用。
 * - 后台任务回执（availability=refreshing + job_id）由 view 层渲染为
 *   「正在生成」缺口，自动轮询 /refresh-jobs（AbortController 随页取消）。
 *
 * 生命周期（G-U04 / G-P03）：
 * - renderPage 立即渲染稳定四区骨架（loading phase），mount() 发起取数；
 * - 切换时保留导航。仅当所选范围的新发布通过检查才展示行情；
 * - 每次取数持有单调递增 token，晚到的响应/失败一律丢弃（旧响应覆盖新选择 0 次）；
 * - 后台按固定节奏只读重读（自动暂停于隐藏页），destroy() 一次回收：
 *   中断请求、停轮询、移除监听器与命令、取消合帧渲染。
 * - 本模块不自建页面计时器：轮询节拍由 ui/automaticRead.js 统一管理，
 *   便于一次性 stop()（离页后无遗留 timer）。
 *
 * URL 状态写入沿用 main.js 的 history.state 形状（pageId + href），
 * 使 SPA 路由的 popstate 守卫把查询参数变化识别为同页操作。
 */

import { createJudgmentHistory } from "./judgment_history.js";
import { createPlanHistory } from "./plan_history.js";
import { setRoot, updatePageContext } from "../../core/dom.js";
import { declarePageDataState } from "../../core/shellHealth.js";
import { scheduleExpiry } from "../../ui/expiry.js";
import { mountAutomaticRead } from "../../ui/automaticRead.js";
import { createTaskRereader, waitForPollRemainder } from "../../core/precompute.js";
import { mountPriceChart } from "./chart.js?v=workspace-gate-20261213";
import { mountEvidenceCharts } from "./evidence_charts.js?v=workspace-gate-20261213";
import {
  DEFAULT_VIEW,
  WORKSPACE_VIEWS,
  availabilityLabel,
  formatUtc,
  parseWorkspaceUrlState,
  renderChartPanel,
  renderContextGroups,
  renderEmptyConditions,
  renderReadings,
  renderWorkspaceShell,
  renderVixReading,
  resolveWorkspacePhase,
  resolveWorkspaceSelection,
  selectionFromUrlState,
  serializeWorkspaceUrlState,
  withOverlayPlans,
} from "./view.js?v=workspace-gate-20261213";
import {
  budgetVersionOf,
  buildPlanPayload,
  buildPlanPreview,
  describePlanError,
  describePlanEligibility,
  initialPlanDraft,
  matchesPlanScope,
  planIdempotencyKey,
  planSnapshotId,
  planReasonText,
  validateBudgetTotal,
  validatePlanDraft,
} from "./plan_controls.js";

/** 页面局部样式（模板未挂 link 时由本模块自注入；集成时可移入模板）。 */
export const WORKSPACE_STYLE_HREF = "/static/pages/trading_workspace/workspace.css?v=workspace-ready-20261214";

/** 合同 fixture 的默认取数地址（见文件头「取数接线」）。 */
export const DEFAULT_CONTRACT_URL = "/static/fixtures/trading_workspace/contract_v1_normal.json";

const STYLE_LINK_KEY = "trading_workspace/workspace.css";

/** 后台只读重读节拍：发布快照按 K 线收盘变化，5 分钟足够且不挤占首屏。 */
export const WORKSPACE_REFRESH_INTERVAL_MS = 300000;
/** 单个任务轮询上限，任务轮询使用可取消等待。 */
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
export function buildJudgmentsApiUrl({ opportunityId, instrumentId, horizon, limit, snapshotId } = {}) {
  if (!opportunityId || !instrumentId) return "";
  const params = new URLSearchParams();
  params.set("instrument_id", String(instrumentId));
  if (horizon) params.set("horizon", String(horizon));
  params.set("limit", String(limit || JUDGMENTS_QUERY_LIMIT));
  if (snapshotId) params.set("snapshot_id", String(snapshotId));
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
 *   3. fail() **绝不**清空 payload：失败只记录原因，旧发布留在内部。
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
    const deadline = AbortSignal.timeout(15000);
    response = await fetch(target, { signal: signal ? AbortSignal.any([signal, deadline]) : deadline, cache: "no-store" });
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
 * 诊断保留在接口与门控状态中，后台重读成功后才恢复可见结果。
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
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(10000)]) : AbortSignal.timeout(10000),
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
  if (!branch || branch[horizon] !== true || branch.local_periods?.[horizon]?.path === "published") return false;
  return true;
}

const referenceCache = new Map();
const referenceTaskAttempts = new Map();

// Each source owns its GET and bounded job loop. Do not wait for unrelated
// bundles or repeat a workspace read to pick up a new indicator publication.
async function followReference(kind, apiUrl, scope, references, signal, changed) {
  let failed = false;
  let higherFailed = false;
  if (!references[kind]) references[kind] = { state: "missing" };
  references[kind].pending = true;
  const publish = () => {
    const ref = references[kind];
    if (failed) ref.state = ["ready", "stale"].includes(ref.state) ? "stale" : "failed";
    const higher = ref.bundle?.higher_timeframe;
    if (higherFailed && higher?.status === "pending") {
      ref.bundle = { ...ref.bundle, higher_timeframe: {
        ...higher, status: "unavailable", refresh_task_key: null,
      } };
    }
    changed?.(kind, references);
  };
  const read = async () => {
    if (signal?.aborted) return;
    const [result] = await Promise.allSettled([loadContractPayload({ apiUrl, signal })]);
    if (signal?.aborted) return;
    const ref = collectReferences({ [kind]: result }, { ...scope, previous: references })[kind];
    ref.pending = Boolean(ref.taskKey);
    references[kind] = ref;
    publish();
  };
  await read();
  if (signal?.aborted) return;
  const higherKey = references[kind]?.higherTaskKey;
  const pending = new Map();
  for (const ref of [references[kind], { taskKey: higherKey }]) {
    if (ref?.taskKey) pending.set(ref.taskKey, ref);
  }
  const reread = createTaskRereader(read);
  // A slow higher timeframe must not delay the current chart. Both keys
  // still share a single ordered stream of structure bundle reads.
  await Promise.allSettled([...pending.values()].map(async (ref) => {
    const { taskKey } = ref;
    const attemptKey = `${kind}|${ref.taskKey}`;
    const interval = 1500;
    while (!signal?.aborted) {
      if (referenceTaskAttempts.size >= 64) referenceTaskAttempts.clear();
      const count = (referenceTaskAttempts.get(attemptKey) || 0) + 1;
      referenceTaskAttempts.set(attemptKey, count);
      const started = performance.now();
      const [result] = await Promise.allSettled([loadContractPayload({
        apiUrl: `/api/v1/precompute/tasks/${encodeURIComponent(taskKey)}?wait_ms=${interval}`,
        signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(10000)]) : AbortSignal.timeout(10000),
      })]);
      if (signal?.aborted) return;
      const status = result.value?.status;
      if (["running", "queued"].includes(status) && count < WORKSPACE_REFRESH_POLL_MAX) {
        await waitForPollRemainder(started, interval, signal);
        continue;
      }
      referenceTaskAttempts.delete(attemptKey);
      if (["completed", "success"].includes(status)) return reread();
      if (taskKey === higherKey) higherFailed = true;
      else failed = true;
      publish();
      return;
    }
  }));
  // A completed task can still return the rejected version. A task key alone
  // is not evidence that another read is running.
  if (!signal?.aborted && references[kind].pending) {
    references[kind].pending = false;
    publish();
  }
}

export async function loadWorkspacePayload({
  pathname,
  horizon,
  instrument,
  product,
  signal,
  capabilities,
  onReference,
} = {}) {
  const market = String(pathname || "").includes("traditional") ? "traditional" : "crypto";
  // 能力未就绪时不发机会请求：直接抛缺口错误，由调用方渲染缺口与恢复动作。
  // C71：不得降级到 fixture 示例。
  if (!capabilityReady(capabilities, market, horizon)) {
    const branch = capabilities ? capabilities[market] : null;
    const reason = branch?.local_periods?.[horizon]?.reason || branch?.reason || "workspace_capability_unavailable";
    const failure = new Error("workspace capability unavailable");
    failure.code = reason;
    throw failure;
  }
  const apiUrl = buildWorkspaceApiUrl({ pathname, horizon, instrument, product });
  const contextUrl = apiUrl.replace("/opportunities?", "/context?");
  const urls = referenceUrls(instrument, horizon);
  const referenceKey = JSON.stringify([market, instrument, horizon, product || ""]);
  const previous = referenceCache.get(referenceKey);
  const references = collectReferences({}, { instrument, horizon, previous });
  if (previous?.dailySma?.bundle) {
    references.dailySma = { ...previous.dailySma, taskKey: null, state: "stale" };
  }
  const main = loadContractPayload({ apiUrl, signal });
  const loaded = { payload: null, degraded: false, reason: null };
  let context;
  const pending = Promise.allSettled([
    ...Object.entries(urls).filter(([, url]) => url).map(([kind, url]) =>
      followReference(kind, url, { instrument, horizon }, references, signal, onReference)),
    loadContractPayload({ apiUrl: contextUrl, signal }).then(
      value => { context = { context: value }; },
      () => { context = { context_error: true }; },
    ).then(() => {
      if (loaded.payload && !signal?.aborted) {
        Object.assign(loaded.payload, context);
        onReference?.("context", references);
      }
    }),
  ]);
  const payload = await main;
  // Headless callers without a subscriber receive a settled snapshot.
  if (!onReference) await pending;
  if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
  Object.assign(payload, context, { references });
  if (referenceCache.size >= 16) referenceCache.clear();
  referenceCache.set(referenceKey, references);
  loaded.payload = payload;
  return loaded;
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
  const state = { ...window.history.state, pageId: document.body.dataset.page, href: targetHref };
  if (replace) window.history.replaceState(state, "", targetHref);
  else window.history.pushState(state, "", targetHref);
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
  refreshing: "正在更新",
  stale: "暂无行情",
  error: "暂无行情",
};

// Never seed visible content from a previous mount. The backend owns recovery.
export function publicationReady(payload, now = Date.now()) {
  const f = payload?.freshness;
  if (payload?.availability !== "ready" || f?.state !== "fresh" ||
      typeof payload.snapshot_id !== "string" || !payload.snapshot_id || payload.snapshot_id.startsWith("missing:") ||
      payload.refreshing || payload.refresh_job || payload.is_stale) return false;
  if (payload.gaps?.some(code => ["candle_stale", "candle_provisional_only", "no_closed_candles"].includes(code))) return false;
  const view = payload.published_view || payload.published_views?.find(item => item.snapshot_id === payload.snapshot_id);
  if (!view || view.snapshot_id !== payload.snapshot_id || view.system_availability !== "ready") return false;
  const deadline = publicationDeadline(f);
  return deadline === null || now <= deadline;
}

function publicationDeadline(f) {
  if (f?.max_age_seconds == null) return null;
  const closed = Date.parse(f.last_bar_close);
  const maxAge = Number(f.max_age_seconds);
  return Number.isFinite(closed) && Number.isFinite(maxAge) && maxAge > 0
    ? closed + maxAge * 1000 : NaN;
}

const pollAttempts = new Map();

// Follow the receipt, not the whole page. Reloading versions, context and all
// reference bundles on each tick cancels work that may already be completing.
async function followPublication(loaded, scope, signal) {
  const previous = loaded.payload;
  const receipt = previous.refresh_job ? {
    ...previous, job_id: previous.refresh_job.job_id, view_key: previous.refresh_view_key,
    job_phase: previous.refresh_job.phase, job_progress: previous.refresh_job.progress,
  } : previous;
  if (workspaceIdentityMismatch(receipt, scope) || !receipt.job_id || !receipt.view_key) {
    throw workspaceFailure("identity_mismatch");
  }
  const attemptKey = `refresh|${receipt.job_id}`;
  const apiUrl = `/api/v1/trading-workspace/opportunities/refresh/${encodeURIComponent(receipt.job_id)}`;
  const status = document.querySelector('.tws-root[data-ws-phase="loading"] [data-region="readings"] .tws-caption');
  const showProgress = (phase, progress) => {
    if (!status?.isConnected || signal.aborted) return;
    const message = phase === "queued" ? "正在准备行情" : "正在更新行情";
    const percent = Number.isInteger(progress) && progress > 0 && progress < 100 ? ` · ${progress}%` : "";
    status.textContent = message + percent;
  };
  showProgress(receipt.job_phase, receipt.job_progress);
  try {
    for (;;) {
      signal.throwIfAborted();
      const attempts = (pollAttempts.get(attemptKey) || 0) + 1;
      if (attempts > WORKSPACE_REFRESH_POLL_MAX) throw workspaceFailure("refresh_timeout");
      pollAttempts.set(attemptKey, attempts);
      const started = performance.now();
      const interval = Math.min(WORKSPACE_REFRESH_RETRY_MS, 500 * attempts);
      let job;
      try {
        job = await loadContractPayload({
          apiUrl: `${apiUrl}?wait_ms=${Math.min(interval, 1500)}`,
          signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
        });
      } catch (error) {
        signal.throwIfAborted();
        if (error.code !== "network" && !(error.status >= 500)) throw error;
        await waitForPollRemainder(started, interval, signal);
        continue;
      }
      if (job.job_id !== receipt.job_id || job.view_key !== receipt.view_key || (receipt.dedupe_key && job.dedupe_key !== receipt.dedupe_key)) {
        throw workspaceFailure("identity_mismatch");
      }
      if (["queued", "running"].includes(job.status)) {
        showProgress(job.phase || job.status, job.progress);
        await waitForPollRemainder(started, interval, signal);
        continue;
      }
      if (job.status !== "success" || !job.snapshot_id || job.snapshot_id.startsWith("missing:")) {
        throw workspaceFailure(job.error_code || "refresh_failed");
      }
      const fresh = await loadContractPayload({
        apiUrl: `${buildWorkspaceApiUrl(scope)}&t=${Date.now()}`, signal,
      });
      signal.throwIfAborted();
      if (fresh.snapshot_id !== job.snapshot_id || fresh.snapshot_id === previous.snapshot_id ||
          fresh.availability === "refreshing" ||
          fresh.instrument_id !== scope.instrument || fresh.market !== scope.market || fresh.horizon !== scope.horizon) {
        throw workspaceFailure("identity_mismatch");
      }
      const { context, context_error, references } = receipt;
      loaded.payload = { ...fresh, context, context_error, references };
      return;
    }
  } finally {
    pollAttempts.delete(attemptKey);
  }
}

function workspaceFailure(code) {
  return Object.assign(new Error("Workspace publication unavailable"), { code });
}

export async function renderPage({ commands } = {}) {
  ensureWorkspaceStyles();

  let destroyed = false;
  const gate = createWorkspaceRequestGate();
  let instrumentOptions = null;
  let displayAllowed = false;
  let waitingForRecovery = false;
  let cancelPublicationExpiry = null;
  let vix = { state: "loading", row: null };
  let vixController = null;
  let cancelVixExpiry = null;

  function updateVixReading() {
    cancelVixExpiry?.();
    const reading = document.querySelector("[data-ws-vix-reading]");
    if (!reading || destroyed) return;
    reading.innerHTML = renderVixReading(vix);
    cancelVixExpiry = scheduleExpiry(vix.quote?.valid_until, updateVixReading);
  }

  async function refreshVix() {
    if (vixController) return;
    const controller = new AbortController();
    vixController = controller;
    try {
      const read = (apiUrl) => loadContractPayload({ apiUrl, signal: controller.signal });
      const [live, archive] = await Promise.allSettled([
        read("/api/v1/indicators/vix/quote"),
        read("/api/v1/indicators/observations?indicator_key=vix&source_ref=fred%3AVIXCLS&limit=1"),
      ]);
      if (controller.signal.aborted) return;
      const received = live.status === "fulfilled" && live.value?.observed_at;
      const hasArchive = archive.status === "fulfilled" && Array.isArray(archive.value);
      vix = {
        quote: received ? live.value : vix.quote,
        quoteFailed: !received,
        state: hasArchive ? "ready" : "failed",
        row: hasArchive ? archive.value[0] || null : vix.row,
      };
    } finally {
      if (vixController === controller) vixController = null;
    }
    if (destroyed || controller.signal.aborted) return;
    updateVixReading();
  }
  let degraded = false;
  let degradeReason = null;
  let focusSelector = null;
  let automaticRead = null;
  let referenceWatch = null;

  // Update only dependent panels. The structure preview and expanded chart
  // may both be using analysis candles until paired structure data arrives.
  function updateReference(ticket, kind, references) {
    const { payload, payloadMeta } = gate.state;
    if (!displayAllowed || !gate.isCurrent(ticket) || payload?.references !== references) return;
    const root = document.querySelector(".tws-root");
    if (!root) return;
    const selection = resolveWorkspaceSelection(payload, { ...payloadMeta.urlState, choiceKey });
    if (kind === "context") {
      const band = root.querySelector('[data-region="evidence"]');
      band?.querySelector(".tws-evidence-grid")?.remove();
      band?.insertAdjacentHTML("afterbegin", renderContextGroups(selection));
      return;
    }
    const section = kind === "dailySma" ? "analysis" : kind;
    const fallbackChanged = kind === "analysis" && !hasPublishedChart(selection.references.structure);
    const template = document.createElement("template");
    template.innerHTML = renderReadings(selection, fallbackChanged ? null : section);
    for (const name of fallbackChanged ? ["analysis", "structure"] : [section]) {
      const selector = `[data-ws-reference="${name}"]`;
      const old = root.querySelector(selector);
      const next = template.content.querySelector(selector);
      if (!old || !next || old.isEqualNode(next)) continue;
      old.replaceWith(next);
      // Only technical mini charts own keyboard and pointer readouts.
      if (name === "analysis") {
        evidenceHandle?.destroy();
        evidenceHandle = mountEvidenceCharts(root);
      }
    }
    const empty = root.querySelector("[data-ws-condition-state]");
    if (empty) empty.outerHTML = renderEmptyConditions(payload, selection);
    if (kind === "structure" || fallbackChanged) chartHandle?.refresh(selection.references);
  }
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
    collapsed: false,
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
    // Keep the opportunity's full revision chain, but only show it against
    // the publication currently displayed in the workspace.
    const publication = planSnapshotId(selection);
    return {
      publication,
      opportunityId: String(opportunityId),
      instrumentId: String(instrumentId),
      horizon: selection.horizon || null,
      key: [selection.market || "", selection.horizon || "", instrumentId, String(opportunityId), publication].join("|"),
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
  let chartScope = null;
  let evidenceHandle = null;
  // 用户手动保存/读回的计划：按 plan_id 叠加到载荷计划列表（只用于渲染）。
  let savedPlans = [];
  // 独立保存预留摘要。旧版本不能进入主计划索引或为新草案补价位。
  let reservations = [];
  let reservationWarning = "";
  let restoredOpportunity = "";
  // A local choice only changes which row of the displayed publication we inspect.
  // No workspace reload, URL mutation or cross-instrument preference.
  let choiceKey = null;
  const displayedState = (state, fallback) => ({
    ...(state.payloadMeta?.urlState || fallback), choiceKey,
  });
  // 预算声明输入的展开状态（默认收起：多数用户先声明一次就够）。
  let budgetFormOpen = false;
  let budgetDraft = "";
  let restoredScope = "";
  let plansListInFlight = null;

  const resetPlanUi = () => {
    planUi.stage = "idle";
    planUi.saved = null;
    budgetFormOpen = false;
    budgetDraft = "";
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
      if (signal?.aborted) return { ok: false, code: "aborted" };
      return { ok: false, status: null, payload: null, code: "network" };
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      if (signal?.aborted) return { ok: false, code: "aborted" };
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
    // 保存/预留/释放的读回优先于更早发出的列表和明细。
    plansListInFlight?.abort();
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
  const planScopeFor = (urlState) => {
    if (!urlState || !urlState.instrument || !urlState.horizon) return null;
    return {
      instrumentId: urlState.instrument,
      horizon: urlState.horizon,
      market: urlState.market || null,
    };
  };

  const scopeKey = (scope) => scope ? [scope.market, scope.horizon, scope.instrumentId].join("|") : "";

  const planSignature = (context) =>
    context
      ? [context.market, context.horizon, context.instrumentId, context.opportunityId, context.snapshotId].join("|")
      : "";

  /** 读回计划（保存后必做：只信读回值，不信本地草案）。 */
  const readBackPlan = async (planId, signal) => {
    const result = await planRequest(`/${encodeURIComponent(planId)}`, { signal });
    if (!result.ok || result.payload?.plan_id !== planId) {
      return { ok: false, error: describePlanError(result) };
    }
    return { ok: true, plan: result.payload };
  };

  /** 每个机会只保留最新读回版本，防止读取失败时重新启用旧版动作。 */
  const rememberSavedPlan = (plan) => {
    if (!plan || typeof plan !== "object" || !plan.plan_id) return;
    reservations = reservations.filter((item) => item.plan_id !== plan.plan_id);
    if (plan.status === "reserved") reservations.unshift(plan);
    savedPlans = [plan, ...savedPlans.filter((item) =>
      item.plan_id !== plan.plan_id && item.opportunity_id !== plan.opportunity_id)];
  };

  // -------------------------------------------------------------------
  // 重载回填：按 scope 查计划列表，内容一律重新 GET
  //
  // 2026-11-19：后端已提供 GET /plans（按 instrument/horizon 列该 scope 的计划）。
  // 此前只能把**本会话**见过的 plan_id 存进 sessionStorage，重载后按 id 逐个回填，
  // 换标签页或换设备就看不到已有计划。现在改为：
  //   1) 按当前机会过滤列表，避免其他机会的近期记录挤占首页；
  //   2) 主计划只取最新明细，独立保留旧版预留摘要，释放前再核对明细；
  //   3) 截断时单独查询仍预留的版本，避免逐条拉取历史详情。
  //
  // 四条边界：列表 200 + 空数组 = 该 scope 确实没有计划（不是错误，不重试、
  // 不显示 spinner）；total > plans.length 时说明还有更早计划未列出；读单个计划
  // 失败只丢弃该条，不编造；任何失败都不影响主流程。
  // -------------------------------------------------------------------

  /** 按 scope 拉计划摘要列表；失败返回 null（调用方据此保持现状，不清空）。 */
  async function listPlansForScope({ instrumentId, horizon, market, opportunityId }, signal, reservedOnly = false) {
    if (!instrumentId || !horizon) return null;
    const params = new URLSearchParams({
      instrument_id: String(instrumentId),
      horizon: String(horizon),
      opportunity_id: opportunityId,
      limit: reservedOnly ? "100" : "20",
    });
    if (reservedOnly) params.set("status", "reserved");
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

  /** 只有最新明细可以回填主计划，不能让读取失败的版本回退到旧记录。 */
  const restoreSavedPlans = async (signal) => {
    try {
      const selection = selectionForPlan();
      const scope = planContextFor(selection);
      if (!scope?.opportunityId || scope.opportunityId !== restoredOpportunity || scopeKey(scope) !== restoredScope) return;
      const listed = await listPlansForScope(scope, signal);
      if (destroyed || signal.aborted) return;
      if (!listed) return; // 读失败保持现状，不清空已展示的计划
      const summary = listed.plans[0];
      const morePlans = Math.max(0, listed.total - listed.plans.length);
      const [detail, held] = await Promise.all([
        summary?.plan_id ? readBackPlan(summary.plan_id, signal) : null,
        morePlans ? listPlansForScope(scope, signal, true) : listed,
      ]);
      if (destroyed || signal.aborted || scope.opportunityId !== restoredOpportunity || scopeKey(scope) !== restoredScope) return;
      const latest = detail?.plan;
      const verified = matchesPlanScope(latest, selection)
        && summary.opportunity_id === latest.opportunity_id
        && summary.snapshot_id === latest.snapshot_id;
      const changed = summary || savedPlans.length || reservations.length || reservationWarning;
      savedPlans = verified ? [latest] : [];
      reservations = (held?.plans || []).filter((item) =>
        matchesPlanScope(item, selection) && item.snapshot_id && item.status === "reserved"
        && item.plan_id !== summary?.plan_id);
      if (verified && latest.status === "reserved") reservations.unshift(latest);
      reservationWarning = !held ? "旧版预留读取失败，请重新读取。"
        : held.total > held.plans.length ? `另有 ${held.total - held.plans.length} 条预留未显示，释放后请重新读取。`
        : summary && !verified ? "最新计划未能核实，请重新读取。" : "";
      if (changed) render();
    } finally {
      if (plansListInFlight?.signal === signal) plansListInFlight = null;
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
      planAbort?.abort();
      resetPlanUi();
      planUi.draft = context && describePlanEligibility(selection).eligible
        ? initialPlanDraft(selection)
        : null;
    }
    const activePlan = selection.plan && typeof selection.plan === "object" ? selection.plan : null;
    // 已读回计划只在"属于当前机会"时接管右栏（旧快照计划仍展示，但由
    // view.js 的"绑定快照"行说明它不是当前快照）。
    if (matchesPlanScope(activePlan, selection) && savedPlans.includes(activePlan)) {
      planUi.saved = activePlan;
      planUi.budgetVersion = planUi.budgetVersion || budgetVersionOf(activePlan);
      if (planUi.stage === "idle") planUi.stage = "saved";
    } else {
      planUi.saved = null;
      if (planUi.stage === "saved") planUi.stage = "idle";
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
      planUi: { ...planUi, budgetFormOpen, budgetDraft, reservationWarning,
        otherReservations: reservations.filter((item) =>
          item.plan_id !== activePlan?.plan_id && matchesPlanScope(item, selection)) },
      judgmentUi: {
        collapsed: judgmentUi.collapsed,
        stage: judgmentUi.stage,
        payload: judgmentUi.payload,
        error: judgmentUi.error,
        notice: judgmentUi.notice,
      },
      planContext: context,
      judgmentContext,
    };
  };

  // The archive is independent of the current setup. All detail and review
  // requests use identities read back from the saved plan, not today's head.
  const reviewUrl = plan => buildJudgmentsApiUrl({
    instrumentId: plan.instrument_id, opportunityId: plan.opportunity_id,
    horizon: plan.horizon, snapshotId: plan.snapshot_id, limit: 1,
  });
  const judgmentsArchive = createJudgmentHistory({ read: judgmentRequest, reviewUrl });
  const history = createPlanHistory({
    plansUrl: PLANS_API_ROOT,
    read: judgmentRequest,
    reviewUrl,
    canAct: scope => {
      const current = readUrlState();
      return current.market === scope.market && current.instrument === scope.instrument_id &&
        current.horizon === scope.horizon && !["saving", "reserving", "releasing"].includes(planUi.stage);
    },
    release: (plan, signal) => planRequest(`/${encodeURIComponent(plan.plan_id)}/release`,
      { method: "POST", body: {}, signal }),
    onReleased: plan => {
      plansListInFlight?.abort();
      reservations = reservations.filter(item => item.plan_id !== plan.plan_id);
      if (savedPlans.some(item => item.plan_id === plan.plan_id)) rememberSavedPlan(plan);
      planUi.budget = null;
      render();
      if (restoredOpportunity) {
        plansListInFlight = new AbortController();
        void restoreSavedPlans(plansListInFlight.signal).catch(() => {});
      }
    },
  });

  const render = () => {
    if (destroyed) return null;
    // Never feed an old publication to folded charts, plans or evidence, even
    // when a late reference or history callback requests another render.
    const current = gate.state;
    const state = displayAllowed && publicationReady(current.payload) ? current : {
      ...current, payload: null, payloadMeta: null, hasPayload: false,
    };
    const urlState = readUrlState();
    const phase = waitingForRecovery ? "error" : resolveWorkspacePhase({
      hasPayload: state.hasPayload,
      refreshing: state.inflight,
      refreshFailed: !state.inflight && Boolean(state.failure),
      seeded: state.seeded && !state.inflight,
      // 静默重读不在界面上声称"正在刷新"：避免每轮插入再撤掉横幅造成重排。
      quiet: state.quietRead,
    });

    // Use the publication's own identity only after validation.
    const shownUrlState = {
      ...(state.payloadMeta && state.payloadMeta.urlState ? state.payloadMeta.urlState : urlState),
      choiceKey,
    };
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

    const previousConditions = document.querySelector("[data-ws-condition-fold]");
    const restoreConditionsFocus = previousConditions && previousConditions.querySelector("summary") === document.activeElement;
    const scope = JSON.stringify([selection.market, selection.instrument?.instrument_id, selection.product, selection.horizon]);
    const previousChart = document.querySelector("[data-ws-chart-fold]");
    // The loading shell has no published instrument or resolved product. Keep
    // an early expand only for the request that supplied this first snapshot.
    const pendingScope = "pending|" + workspaceSelectionKey(shownUrlState);
    const keepChartOpen = previousChart?.open && (chartScope === scope || chartScope === pendingScope);
    const restoreChartFocus = previousChart?.querySelector("summary") === document.activeElement;
    chartScope = state.hasPayload ? scope : pendingScope;
    const entering = phase === "ready" && document.querySelector('.tws-root:not([data-ws-phase="ready"])');
    const root = setRoot(
      renderWorkspaceShell(state.payload, selection, {
        instrumentOptions,
        vix,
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
    if (entering) root.querySelector(".tws-root")?.setAttribute("data-ws-enter", "");
    const archive = root.querySelector("[data-ws-history]");
    const judgmentsPanel = root.querySelector("[data-ws-judgment-history]");
    const outsideScope = urlState.market !== selection.market || urlState.horizon !== selection.horizon ||
      Boolean(urlState.instrument && urlState.instrument !== selection.instrument?.instrument_id);
    if (archive) archive.hidden = outsideScope;
    if (judgmentsPanel) judgmentsPanel.hidden = outsideScope;
    history.mount(outsideScope ? null : archive, selection);
    judgmentsArchive.mount(outsideScope ? null : judgmentsPanel, selection);
    const conditions = root.querySelector("[data-ws-condition-fold]");
    if (conditions && focusSelector?.startsWith("[data-ws-opportunity=")) {
      conditions.open = true;
    } else if (previousConditions && conditions && previousConditions.dataset.wsConditionFold === conditions.dataset.wsConditionFold) {
      conditions.open = previousConditions.open;
      if (restoreConditionsFocus) conditions.querySelector("summary").focus({ preventScroll: true });
    }

    // 首屏只绘制研判配图。打开价格明细时，使用本次显示的快照装配逐根读值图。
    if (chartHandle) {
      chartHandle.destroy();
      chartHandle = null;
    }
    const chartFold = root.querySelector("[data-ws-chart-fold]");
    if (chartFold) {
      const chartBody = chartFold.querySelector("[data-ws-chart-body]");
      let interaction = null;
      const mountChartBody = (html) => {
        interaction?.destroy();
        chartBody.innerHTML = html;
        interaction = mountPriceChart(chartBody);
      };
      const syncChart = () => {
        if (!state.hasPayload) return;
        if (chartFold.open && !interaction) {
          mountChartBody(renderChartPanel(state.payload, selection));
        } else if (!chartFold.open && interaction) {
          interaction.destroy();
          interaction = null;
          chartBody.replaceChildren();
        }
      };
      chartFold.open = Boolean(keepChartOpen);
      chartFold.addEventListener("toggle", syncChart);
      syncChart();
      if (restoreChartFocus) chartFold.querySelector("summary").focus({ preventScroll: true });
      chartHandle = {
        refresh(references) {
          // Late references replace the original projection even if collapsed.
          selection.references = references;
          if (!chartFold.open) return;
          const html = renderChartPanel(state.payload, selection);
          // Empty and ready use different markup. Never retain the old
          // canvas (or its listeners) when the new window cannot be drawn.
          if (!interaction?.refresh?.(html)) mountChartBody(html);
        },
        destroy() {
          chartFold.removeEventListener("toggle", syncChart);
          interaction?.destroy();
        },
      };
    }
    evidenceHandle?.destroy();
    evidenceHandle = mountEvidenceCharts(root);
    const status = phase === "ready" ? availabilityLabel(selection.publishedView?.system_availability || "ready")
      : PHASE_STATUS_TEXT[phase] || "数据准备中";
    updatePageContext({
      instrument: selection.instrument ? selection.instrument.instrument_id : "",
      timeframe: horizonLabelOf(selection.horizon),
      status,
      updatedAt: (() => {
        if (!state.hasPayload || !selection.publishedView) return "";
        return formatUtc(selection.publishedView.as_of) || "";
      })(),
    });
    focusAfterRender(root, focusSelector);
    focusSelector = null;
    return root;
  };

  function showOpportunity(resolved, quiet = false) {
    const nextScope = scopeKey(planScopeFor(readUrlState()));
    const nextOpportunity = resolved.activeRow?.opportunity?.opportunity_id || "";
    const opportunityChanged = nextOpportunity !== restoredOpportunity;
    if (opportunityChanged) {
      plansListInFlight?.abort();
      planAbort?.abort();
      reservations = [];
      reservationWarning = "";
      savedPlans = [];
      restoredOpportunity = nextOpportunity;
    }
    render();
    if (nextScope && (nextScope !== restoredScope || opportunityChanged || !quiet) &&
        !["saving", "reserving", "releasing"].includes(planUi.stage)) {
      plansListInFlight?.abort();
      plansListInFlight = new AbortController();
      restoredScope = nextScope;
      void restoreSavedPlans(plansListInFlight.signal).catch(() => {});
    }
  }

  function chooseOpportunity(button) {
    const state = gate.state;
    const urlState = readUrlState();
    if (!state.hasPayload || !restoredScope || scopeKey(planScopeFor(urlState)) !== restoredScope ||
        ["saving", "reserving", "releasing"].includes(planUi.stage)) return;
    const selection = resolveWorkspaceSelection(state.payload, displayedState(state, urlState));
    const row = selection.choices.find(item => item.opportunity.opportunity_id === button.dataset.wsOpportunity);
    if (!row || row === selection.activeRow) return;
    choiceKey = row.choiceKey;
    focusSelector = selectorForButton(button);
    showOpportunity(resolveWorkspaceSelection(state.payload, displayedState(state, urlState)));
  }

  /**
   * 读取一次工作区。返回 true=成功（含可见降级），false=失败。
   * 失败只记录原因，不清空已到达的载荷（LKG 保留）。
   */
  const load = async ({ signal: outerSignal, quiet = false } = {}) => {
    if (destroyed) return false;
    referenceWatch?.abort();
    const urlState = readUrlState();
    if (restoredScope && restoredScope !== scopeKey(planScopeFor(urlState))) {
      choiceKey = null;
      plansListInFlight?.abort();
      planAbort?.abort();
      restoredScope = "";
      restoredOpportunity = "";
      reservations = [];
      reservationWarning = "";
      savedPlans = [];
      planSelectionKey = "";
      resetPlanUi();
    }
    if (!quiet) {
      displayAllowed = false;
      waitingForRecovery = false;
      cancelPublicationExpiry?.();
    }
    const ticket = gate.begin({
      key: workspaceSelectionKey(urlState),
      urlState,
      // 后台节拍重读：已展示内容保持不变，界面不声称"正在刷新"。
      quiet: Boolean(quiet) && gate.state.hasPayload && displayAllowed,
    });
    if (!ticket) return false;
    if (!quiet || (!displayAllowed && !waitingForRecovery)) render();
    const signal = outerSignal ? AbortSignal.any([ticket.signal, outerSignal]) : ticket.signal;
    try {
      // 先探测能力：未就绪的视图直接降级，不发失败请求（避免 console 错误）。
      // 必须带 market：否则 /traditional 会用 crypto 的默认标的探测。
      const needsVix = urlState.market === "traditional" && urlState.instrument === "xqqq-usdt";
      if (needsVix) void refreshVix();
      else {
        cancelVixExpiry?.();
        vixController?.abort();
        vixController = null;
      }
      const capabilities = await loadWorkspaceCapabilities({
        market: urlState.market,
        instrument: urlState.instrument,
        signal,
      });
      if (!gate.isCurrent(ticket)) return false;
      const effectiveId = urlState.instrument || capabilities?.default_instrument_id;
      const ids = capabilities?.instruments?.[urlState.market];
      if (Array.isArray(ids) && ids.length) {
        const changed = !instrumentOptions || ids.join("|") !== instrumentOptions.join("|");
        instrumentOptions = ids;
        if (changed) render();
      }
      // 未指定标的时用实例声明的该市场默认标的（不在前端写死）。
      const effectiveInstrument = effectiveId || null;
      referenceWatch = new AbortController();
      const loaded = await loadWorkspacePayload({
        pathname: window.location.pathname,
        horizon: urlState.horizon,
        instrument: effectiveInstrument,
        product: urlState.product,
        signal: AbortSignal.any([signal, referenceWatch.signal]),
        onReference: (kind, references) => updateReference(ticket, kind, references),
        capabilities,
        // C71：失败直接抛出，由 gate.fail 记录原因；
        // 不得用示例合同顶替可核验结果，也不得用旧示例冒充真实行情。
      });
      if (!gate.isCurrent(ticket)) return false;
      const refreshJob = loaded.payload.refresh_job;
      if (loaded.payload.availability === "refreshing" ||
          (refreshJob && ["queued", "running"].includes(refreshJob.status))) {
        if (displayAllowed || waitingForRecovery) {
          displayAllowed = false;
          waitingForRecovery = false;
          render();
        }
        await followPublication(loaded, {
          ...urlState, pathname: window.location.pathname, instrument: effectiveInstrument,
        }, AbortSignal.any([signal, referenceWatch.signal]));
        if (!gate.isCurrent(ticket)) return false;
      }
      const mismatch = workspaceIdentityMismatch(loaded.payload, {
        market: urlState.market,
        horizon: urlState.horizon,
        // 未指定标的时以后端解析出的默认标的为准，否则回显的 instrument_id
        // 与请求里的 null 被判为不一致，成功载荷被丢弃。
        instrument: effectiveInstrument,
      });
      if (mismatch) throw workspaceFailure("identity_mismatch");
      if (!publicationReady(loaded.payload)) throw workspaceFailure("publication_unavailable");
      if (!gate.succeed(ticket, loaded.payload)) return false;
      displayAllowed = true;
      waitingForRecovery = false;
      cancelPublicationExpiry?.();
      const deadline = publicationDeadline(loaded.payload.freshness);
      cancelPublicationExpiry = deadline === null ? null : scheduleExpiry(new Date(deadline).toISOString(), () => {
        if (destroyed || gate.state.payload !== loaded.payload) return;
        displayAllowed = false;
        render();
        automaticRead?.readNow();
      });
      degraded = loaded.degraded;
      degradeReason = loaded.reason;
      declarePageDataState(null);
      declarePageDataState("fresh");
      const resolved = resolveWorkspaceSelection(loaded.payload, { ...urlState, choiceKey });
      if (choiceKey !== resolved.activeRow?.choiceKey) choiceKey = null;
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
      // 只有已确认的标的与周期可恢复计划。首次冷读收到回执时，等真实载荷再恢复。
      showOpportunity(resolved, quiet);
      return true;
    } catch (error) {
      if (destroyed) return false;
      const aborted = signal.aborted;
      if (aborted) {
        // 外signal 取消（隐藏页暂停/宿主中断）不是失败：只结束本次取数，
        // 并复位 inflight，否则后台节拍会被 isBusy() 永久抑制。
        // 若已有更新的请求，cancel 会被 token 校验拒绝（不动新请求状态）。
        if (gate.cancel(ticket)) render();
        return false;
      }
      // 迟到的失败同样不得改写当前状态（用户已经切到别的选择）。
      if (!gate.isCurrent(ticket)) return false;
      displayAllowed = false;
      waitingForRecovery = true;
      cancelPublicationExpiry?.();
      referenceWatch?.abort();
      // 真实失败：页脚必须降级。本页取数走原生 fetch（需要读非 2xx 的
      // detail.code），不经过 core/api.js 的 dataQualityTracker，所以这里显式
      // 声明是页脚唯一的失败证据；否则同一会话早先成功过就永远显示「数据正常」。
      declarePageDataState("degraded");
      gate.fail(ticket, error && error.code ? error.code : "unknown");
      render();
      if (!quiet) automaticRead?.readNow();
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
    const shownUrlState = displayedState(state, readUrlState());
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
      const echo = result.payload;
      if (echo && ((echo.opportunity_id != null && echo.opportunity_id !== context.opportunityId) ||
          (echo.instrument_id != null && echo.instrument_id !== context.instrumentId) ||
          (echo.horizon != null && echo.horizon !== context.horizon))) {
        judgmentUi.error = { code: "identity_mismatch", text: "信号记录与当前机会不匹配，请重新读取。" };
        judgmentUi.stage = "error";
        render();
        return;
      }
      const latest = echo?.judgments?.[0];
      if (context.publication && latest?.snapshot_id && latest.snapshot_id !== context.publication) {
        judgmentUi.error = { code: "publication_mismatch", text: "判断与当前发布版本不同。请刷新工作区，或从历史判断与追踪选择对应版本。" };
        judgmentUi.stage = "error";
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
    if (!readBack.ok || readBack.plan.instrument_id !== context.instrumentId ||
        readBack.plan.opportunity_id !== context.opportunityId ||
        (readBack.plan.snapshot_id && readBack.plan.snapshot_id !== context.snapshotId) ||
        (readBack.plan.horizon && readBack.plan.horizon !== context.horizon) ||
        (readBack.plan.market && readBack.plan.market !== context.market)) {
      planUi.stage = "preview";
      planUi.notice = readBack.error?.text || "计划身份与提交内容不符，请重新读取。";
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
    void history.refresh();
    render();
  };

  // 写入回执不代替读回。无法确认新状态时停止沿用旧按钮，避免重复操作。
  const readAfterBudgetAction = async (plan, payload, signal, historical = false) => {
    const next = payload.plan_id && payload.plan_id !== plan.plan_id
      ? null : await readBackPlan(plan.plan_id, signal);
    if (!isLivePlanOperation(signal)) return false;
    reservations = reservations.filter((item) => item.plan_id !== plan.plan_id);
    const expected = plan.status === "reserved" ? "released" : "reserved";
    if (!next?.ok || !matchesPlanScope(next.plan, selectionForPlan()) ||
        next.plan.snapshot_id !== plan.snapshot_id || next.plan.status !== expected) {
      savedPlans = savedPlans.filter((item) => item.plan_id !== plan.plan_id);
      planUi.saved = null;
      planUi.notice = "预算操作已返回，但计划状态未能核实，请重新读取。";
      planUi.noticeTone = "danger";
      planUi.stage = "idle";
      render();
      return false;
    }
    if (!historical) rememberSavedPlan(next.plan);
    void history.refresh();
    if (payload.budget_after) planUi.budget = payload.budget_after;
    planUi.budgetVersion = budgetVersionOf(payload) || planUi.budgetVersion;
    return true;
  };

  const runPlanReserve = async (plan) => {
    const signal = beginPlanOperation();
    planUi.stage = "reserving";
    planUi.notice = "正在预留研究预算…";
    planUi.noticeTone = "info";
    render();
    const result = await planRequest(
      `/${encodeURIComponent(String(plan.plan_id))}/reserve`,
      { method: "POST", body: planUi.budgetVersion ? { expected_budget_version: planUi.budgetVersion } : {}, signal },
    );
    if (!isLivePlanOperation(signal)) return;
    if (!result.ok) {
      const described = describePlanError(result);
      const extra = described.extra && typeof described.extra === "object" ? described.extra : {};
      let text = described.text;
      if (described.code === "plan_budget_exhausted" && extra.available_risk != null && extra.available_margin != null) {
        text = `${described.text} 当前可用风险额 ${extra.available_risk}，本次请求 ${extra.requested_risk}。可用保证金 ${extra.available_margin}，本次请求 ${extra.requested_margin}。`;
        if (extra.blocked_reasons?.includes("existing_reservations_exceed_budget")) {
          text += "已有预留超过当前声明，请先核对占用。仍可按原额释放。";
        }
      } else if (["plan_current_validity_unverified", "plan_opportunity_terminal", "plan_scope_mismatch", "plan_opportunity_not_published"].includes(described.code)) {
        text = `${described.text} 草稿已保留，未新增预留。`;
      }
      planUi.notice = text;
      planUi.noticeTone = "danger";
      planUi.stage = "saved";
      if (extra.current_budget_version) planUi.budgetVersion = String(extra.current_budget_version);
      render();
      return;
    }
    const payload = result.payload || {};
    if (!await readAfterBudgetAction(plan, payload, signal)) return;
    planUi.notice = payload.replayed
      ? "该计划此前已预留：已按原预留事实重放，未重复占用预算。"
      : "已预留研究预算，可核对下方预算明细。";
    planUi.noticeTone = "info";
    planUi.stage = "saved";
    render();
  };

  const runPlanRelease = async (plan, historical = false) => {
    const signal = beginPlanOperation();
    planUi.stage = "releasing";
    planUi.notice = "正在释放预留…";
    planUi.noticeTone = "info";
    render();
    if (historical) {
      // 旧版只有摘要。释放前重新核对状态与绑定快照，不改当前主计划。
      const detail = await readBackPlan(plan.plan_id, signal);
      if (!isLivePlanOperation(signal)) return;
      if (!matchesPlanScope(detail.plan, selectionForPlan()) ||
          detail.plan.snapshot_id !== plan.snapshot_id || detail.plan.status !== "reserved") {
        reservations = reservations.filter((item) => item.plan_id !== plan.plan_id);
        planUi.stage = "idle";
        planUi.notice = "旧版预留状态未能核实，未提交释放。请重新读取。";
        planUi.noticeTone = "danger";
        render();
        return;
      }
    }
    const result = await planRequest(
      `/${encodeURIComponent(String(plan.plan_id))}/release`,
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
    if (!await readAfterBudgetAction(plan, payload, signal, historical)) return;
    planUi.notice = payload.replayed
      ? "该计划此前已释放：已重放原释放事实，未重复退还。"
      : "已释放预留，预算已按原预留额退回。";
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
    const deficit = [planUi.budget?.available_risk, planUi.budget?.available_margin]
      .some(value => /^-.*[1-9]/.test(String(value)));
    planUi.notice = deficit
      ? "已有预留超过当前声明，请先核对占用。仍可按原额释放。"
      : "研究预算已更新，已有预留和释放记录保持不变。";
    planUi.noticeTone = deficit ? "danger" : "info";
    planUi.stage = planUi.saved ? "saved" : "preview";
    render();
  };

  const runPlanAction = (action, previousId) => {
    if (history.isWriting()) return;
    const current = selectionForPlan();
    const context = planContextFor(current);
    if (!context || context.opportunityId !== restoredOpportunity || scopeKey(context) !== restoredScope ||
        scopeKey(planScopeFor(readUrlState())) !== restoredScope ||
        ["saving", "reserving", "releasing"].includes(planUi.stage)) return;
    const plan = planUi.saved;
    if (action === "release-previous") {
      const previous = current.planUi.otherReservations.find((item) => item.plan_id === previousId);
      if (previous?.status === "reserved" && previous.snapshot_id) void runPlanRelease(previous, true);
      return;
    }
    if (action === "release") {
      if (matchesPlanScope(plan, current) && plan.status === "reserved") void runPlanRelease(plan);
      return;
    }
    if (!describePlanEligibility(current).eligible) return;
    if (action === "preview") {
      runPlanPreview();
    } else if (action === "save") {
      void runPlanSave();
    } else if (action === "reserve") {
      if (matchesPlanScope(plan, current) && plan.status === "draft" &&
          plan.snapshot_id === context.snapshotId) void runPlanReserve(plan);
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
    const toggle = target.closest("[data-ws-judgment-toggle]");
    if (toggle) {
      const body = document.getElementById(toggle.getAttribute("aria-controls"));
      if (body) {
        judgmentUi.collapsed = !body.hidden;
        body.hidden = judgmentUi.collapsed;
        toggle.setAttribute("aria-expanded", String(!body.hidden));
        toggle.textContent = body.hidden ? "展开" : "收起";
      }
      return;
    }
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
      runPlanAction(planAction.getAttribute("data-ws-plan-action"), planAction.dataset.wsPreviousId);
      return;
    }
    const button = target.closest(
      "[data-ws-horizon], [data-ws-instrument], [data-ws-opportunity], [data-ws-retry]",
    );
    if (!button) return;
    if (!button.hasAttribute("data-ws-opportunity")) focusSelector = selectorForButton(button);
    if (button.hasAttribute("data-ws-retry")) {
      void load();
      return;
    }
    const urlState = readUrlState();
    if (button.hasAttribute("data-ws-instrument")) {
      urlState.instrument = button.getAttribute("data-ws-instrument");
      urlState.product = button.getAttribute("data-ws-product") || urlState.product;
    } else if (button.hasAttribute("data-ws-opportunity")) {
      chooseOpportunity(button);
      return;
    } else if (button.hasAttribute("data-ws-horizon")) {
      urlState.horizon = button.getAttribute("data-ws-horizon");
    }
    // 级别回落说明只在解析阶段产生一次，重选后按新状态重新解析。
    applyUrlState(urlState, { replace: false });
    // 不在这里同步重渲染：load() 立即切换到新选择的骨架，避免一次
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
    referenceWatch?.abort();
    cancelVixExpiry?.();
    vixController?.abort();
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
    judgmentsArchive.destroy();
    history.destroy();
    cancelPublicationExpiry?.();
    gate.destroy();
    // 1b) 中断计划动作的在途请求（保存/预留/释放）：离页后不得再改状态。
    plansListInFlight?.abort();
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
    // The stable shell and teardown exist before data arrives. Let navigation
    // unmount this controller immediately while load() follows its own gate.
    backgroundMount: true,
    mount: async () => {
      // Install before the first await so restoring a hidden tab resumes a
      // cancelled cold publication immediately, even during initial mount.
      // Both cold and replacement jobs are followed in place.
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
      await load();
    },
    unmount: async () => {
      teardown();
    },
    /** 与 unmount 等价的显式销毁入口（离页/宿主回收时调用）。 */
    destroy: teardown,
    pause: async () => {
      referenceWatch?.abort();
      automaticRead?.pause();
    },
    resume: async () => {
      automaticRead?.resume();
    },
  };
}
