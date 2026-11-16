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

/**
 * 取合同 payload。真实 API 接入后替换本函数即可（保持返回同形状对象）。
 * 失败抛出带 code 的错误：network / http / payload，不携带内部 URL 或异常栈。
 */
export async function loadContractPayload({ url = DEFAULT_CONTRACT_URL, signal } = {}) {
  let response;
  try {
    response = await fetch(url, { signal, cache: "no-store" });
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    const failure = new Error("contract fetch failed");
    failure.code = "network";
    throw failure;
  }
  if (!response || !response.ok) {
    const failure = new Error("contract fetch not ok");
    failure.code = "http";
    throw failure;
  }
  try {
    return await response.json();
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    const failure = new Error("contract payload invalid");
    failure.code = "payload";
    throw failure;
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
    const root = setRoot(renderWorkspaceShell(body, selection, { phase }), { layout: "workspace" });
    updatePageContext({
      instrument: selection.instrument ? selection.instrument.instrument_id : "",
      timeframe: horizonLabelOf(selection.horizon),
      status:
        phase === "loading"
          ? "数据准备中"
          : phase === "error"
            ? "数据源暂不可用"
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
      payload = await loadContractPayload({ signal });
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
