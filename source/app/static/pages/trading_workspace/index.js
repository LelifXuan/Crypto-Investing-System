/**
 * 交易工作区骨架入口（W1-C / P05.1）。
 *
 * 职责边界：
 * - 渲染与 URL 状态纯函数全部在 view.js（可被 Node 直接校验）；
 * - 本文件只做 DOM 装配、取数生命周期与历史记录接线。
 *
 * 取数接线（P05.1 骨架阶段）：
 * - 渲染输入是 trading-workspace-contract-v1 的 payload。当前默认从
 *   DEFAULT_CONTRACT_URL 取合同 fixture（tests/fixtures/trading_workspace/
 *   contract_v1_normal.json 的同一份内容）；
 * - 真实 API 接入后只替换 loadContractPayload 的实现（或把 DEFAULT_CONTRACT_URL
 *   指向发布接口），渲染层合同不变；
 * - 取数失败显示如实空态与重试入口，不伪造价格、不显示 0 值。
 *
 * 生命周期（G-U04）：
 * - renderPage 立即渲染稳定骨架（loading phase），mount() 发起取数；
 * - popstate 恢复选择（刷新、前进后退均可回到 horizon/instrument/product）；
 * - unmount 中断在途请求并移除全部监听器；不使用页面计时器。
 *
 * URL 状态写入沿用 main.js 的 history.state 形状（pageId + href），
 * 使 SPA 路由的 popstate 守卫把查询参数变化识别为同页操作。
 */

import { setRoot, updatePageContext } from "../../core/dom.js";
import {
  DEFAULT_VIEW,
  WORKSPACE_VIEWS,
  availabilityLabel,
  parseWorkspaceUrlState,
  renderWorkspaceShell,
  resolveWorkspaceSelection,
  selectionFromUrlState,
  serializeWorkspaceUrlState,
} from "./view.js";

/** 页面局部样式（模板未挂 link 时由本模块自注入；集成时可移入模板）。 */
export const WORKSPACE_STYLE_HREF = "/static/pages/trading_workspace/workspace.css";

/** 合同 fixture 的默认取数地址（见文件头「取数接线」）。 */
export const DEFAULT_CONTRACT_URL = "/static/fixtures/trading_workspace/contract_v1_normal.json";

const STYLE_LINK_KEY = "trading_workspace/workspace.css";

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
 * 取合同 payload。真实 API 失败时**降级到 fixture 并标注来源**，
 * 让页面仍可展示结构而不是空白（AGENTS「永远保留缓存降级路径」）。
 * 失败抛出带 code 的错误：network / http / payload，不携带内部 URL 或异常栈。
 */
export async function loadContractPayload({ url, signal, apiUrl } = {}) {
  const target = url || apiUrl || DEFAULT_CONTRACT_URL;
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
  payload.__source = url ? "fixture" : "api";
  return payload;
}

/**
 * 先读真实 API；失败（含 409 未接入/无行情）降级到 fixture 并保留降级原因。
 * 返回 { payload, degraded, reason }——降级不静默，调用方必须展示。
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
  const fallbackToFixture = async (reason) => {
    const payload = await loadContractPayload({ signal });
    return { payload, degraded: true, reason };
  };
  // 能力未就绪时不发机会请求：直接降级并给出明确原因。
  if (!capabilityReady(capabilities, market, horizon)) {
    const branch = capabilities ? capabilities[market] : null;
    const reason = (branch && branch.reason) || "workspace_capability_unavailable";
    return fallbackToFixture(reason);
  }
  const apiUrl = buildWorkspaceApiUrl({ pathname, horizon, instrument, product });
  try {
    const payload = await loadContractPayload({ apiUrl, signal });
    return { payload, degraded: false, reason: null };
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    const reason = error && error.code ? error.code : "unknown";
    try {
      return await fallbackToFixture(reason);
    } catch (fallbackError) {
      if (fallbackError && fallbackError.name === "AbortError") throw fallbackError;
      throw error;
    }
  }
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

export async function renderPage({ commands } = {}) {
  ensureWorkspaceStyles();

  let destroyed = false;
  let abortController = null;
  let payload = null;
  let loadFailed = false;
  // 降级状态（2026-11-17）：真实 API 不可用时回落到 fixture，必须让用户看见，
  // 不得把示例数据当真实行情。
  let degraded = false;
  let degradeReason = null;
  let focusSelector = null;

  const render = () => {
    // 相位由状态推导：有数据一律先渲染（错误不覆盖仍可阅读的旧结果），
    // 无数据时区分「加载中」与「加载失败」。
    const phase = payload ? "ready" : loadFailed ? "error" : "loading";
    const urlState = readUrlState();
    let selection;
    let body = null;
    if (phase === "ready" && payload) {
      selection = resolveWorkspaceSelection(payload, urlState);
      body = payload;
    } else {
      selection = selectionFromUrlState(urlState);
    }
    const root = setRoot(
      renderWorkspaceShell(body, selection, { phase, degraded, degradeReason }),
      { layout: "workspace" },
    );
    updatePageContext({
      instrument: selection.instrument ? selection.instrument.instrument_id : "",
      timeframe: horizonLabelOf(selection.horizon),
      status:
        phase === "loading"
          ? "数据准备中"
          : phase === "error"
            ? "数据源暂不可用"
            : degraded
              ? "示例数据（接口未就绪）"
              : selection.publishedView
                ? availabilityLabel(selection.publishedView.system_availability)
                : "未发布",
      updatedAt:
        phase === "ready" && selection.publishedView && selection.publishedView.as_of
          ? selection.publishedView.as_of
          : "",
    });
    focusAfterRender(root, focusSelector);
    focusSelector = null;
    return root;
  };

  const load = async () => {
    if (destroyed) return;
    if (abortController) abortController.abort();
    abortController = new AbortController();
    const signal = abortController.signal;
    loadFailed = false;
    render();
    try {
      const urlStateForRead = readUrlState();
      // 先探测能力：未就绪的视图直接降级，不发失败请求（避免 console 错误）。
      const capabilities = await loadWorkspaceCapabilities({
        instrument: urlStateForRead.instrument,
        signal,
      });
      const loaded = await loadWorkspacePayload({
        pathname: window.location.pathname,
        horizon: urlStateForRead.horizon,
        instrument: urlStateForRead.instrument,
        product: urlStateForRead.product,
        signal,
        capabilities,
      });
      payload = loaded.payload;
      degraded = loaded.degraded;
      degradeReason = loaded.reason;
      if (destroyed) return;
      // 首次拿到数据后把默认选择写回 URL（replace，不制造历史项），刷新即可恢复。
      const urlState = readUrlState();
      const selection = resolveWorkspaceSelection(payload, urlState);
      applyUrlState(
        {
          horizon: selection.horizon,
          instrument: selection.instrument ? selection.instrument.instrument_id : null,
          product: selection.product,
        },
        { replace: true },
      );
      render();
    } catch (error) {
      if (destroyed || (error && error.name === "AbortError")) return;
      // 失败不清除已到达的 payload：旧结果保持可读，仅在无数据时显示失败空态。
      loadFailed = true;
      render();
    }
  };

  const onRootClick = (event) => {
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
      const row = (payload ? resolveWorkspaceSelection(payload, urlState).opportunityRows : []).find(
        (item) => item.opportunity && item.opportunity.opportunity_id === opportunityId,
      );
      if (row) {
        urlState.horizon = row.opportunity.primary_horizon || urlState.horizon;
        if (row.instrumentId) {
          // 执行产品身份以登记为准（G-D01）：计划只带执行标的，产品沿用该标的身份。
          urlState.instrument = row.instrumentId;
          const matched = (payload.instruments || []).find(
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
    render();
  };

  const onPopState = () => {
    if (destroyed) return;
    render();
  };

  const root = render();
  root.addEventListener("click", onRootClick);
  window.addEventListener("popstate", onPopState);

  commands?.register({
    id: "workspace:refresh",
    label: "刷新工作区数据",
    run: () => {
      void load();
    },
  });

  return {
    mount: async () => {
      await load();
    },
    unmount: async () => {
      destroyed = true;
      if (abortController) abortController.abort();
      root.removeEventListener("click", onRootClick);
      window.removeEventListener("popstate", onPopState);
    },
    pause: async () => {},
    resume: async () => {},
  };
}
