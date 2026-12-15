import { setRoot, bindTooltipEscape, renderNavSkeleton, revealStagger, clearPageReveals, updatePageContext } from "./core/dom.js";
import { createCommandRegistry } from "./core/commandRegistry.js";
import { renderDisclosureToggle, setDisclosureState } from "./ui/disclosure.js";
import { dataQualityTracker } from "./core/api.js";
import { registerDataQualityTracker, startShellHealth } from "./core/shellHealth.js";

// P1-STATE-001: shell health chips start as "unknown" and turn truthful on
// evidence — service state from /health polls, data state from api.js's
// request-outcome tracker. startShellHealth() is idempotent across SPA boots.
startShellHealth();
registerDataQualityTracker(dataQualityTracker);
import { mountCommandPalette } from "./ui/commandPalette.js";
import { registerOverlay, LAYER, isTopOverlay } from "./ui/overlayCoordinator.js";

const assetVersion = window.__ASSET_VERSION__ ? `?v=${encodeURIComponent(window.__ASSET_VERSION__)}` : "";
const moduleLoadPromises = new Map();
const loadPageModule = (path) => {
  if (!moduleLoadPromises.has(path)) {
    const versionedPath = assetVersion
      ? `${path}${path.includes("?") ? "&" : "?"}${assetVersion.slice(1)}`
      : path;
    const p = import(versionedPath);
    moduleLoadPromises.set(path, p);
    // 2026-08-18: if the import fails (truncated network response →
    // "Unexpected end of input"), evict the rejected promise so the
    // next navigation retries instead of permanently serving the cached
    // failure until hard refresh.
    p.catch(() => {
      if (moduleLoadPromises.get(path) === p) {
        moduleLoadPromises.delete(path);
      }
    });
  }
  return moduleLoadPromises.get(path);
};

const pageModules = {
  "research-workbench": () => loadPageModule("./pages/research.js"),
  "market-analysis": () => loadPageModule("./pages/analysis.js"),
  "stock-analysis": () => loadPageModule("./pages/analysis.js"),
  "traditional-analysis": () => loadPageModule("./pages/analysis.js"),
  // FIX-2 / P1-2 (2026-11-16): cross_page_check 渲染迁入后为契约级变更，
  // 按 ai-strategy 先例钉住模块版本，确保旧缓存不再继续服务无核验注记的旧页。
  "monitoring-overview": () => loadPageModule("./pages/monitoringHome.js?v=cross-page-check-v1"),
  "market-structure": () => loadPageModule("./pages/structure/index.js"),
  "stock-structure": () => loadPageModule("./pages/structure/index.js"),
  "traditional-structure": () => loadPageModule("./pages/structure/index.js"),
  "market-events": () => loadPageModule("./pages/market_events.js"),
  "macro-calendar": () => loadPageModule("./pages/macro_calendar.js"),
  "knowledge-base": () => loadPageModule("./pages/knowledge.js"),
  "cn-etf": () => loadPageModule("./pages/ashare_etf.js"),
  "ashare-etf": () => loadPageModule("./pages/ashare_etf.js"),
  "gold-allocation": () => loadPageModule("./pages/gold_v5.js"),
  "btc-derivatives": () => loadPageModule("./pages/btc_derivatives.js"),
  "ai-strategy": () => loadPageModule("./pages/strategy.js?v=opportunity-matrix-v2"),
  // 交易工作区（W1-C / P05.1，2026-11-16）：五个交易级别视图共用同一模块，
  // 市场由路径区分（/crypto、/traditional）。与旧页并存至 P10 退役。
  "trading-workspace": () => loadPageModule("./pages/trading_workspace/index.js"),
  // 同模块第二入口：市场由路径区分（/traditional），不复制页面模块。
  "trading-workspace-traditional": () => loadPageModule("./pages/trading_workspace/index.js"),
  // P06：环境与事件合并页。
  "market-context": () => loadPageModule("./pages/market_context/index.js"),
};

const PAGE_META = {
  "research-workbench": { title: "市场研究", group: "研究", route: "/research-page", layout: "research" },
  "monitoring-overview": { title: "监控总览", group: "研究", route: "/monitoring-page", layout: "overview" },
  "market-events": { title: "市场事件", group: "研究", route: "/market-events-page", layout: "overview" },
  "macro-calendar": { title: "宏观日历", group: "研究", route: "/macro-calendar-page", layout: "overview" },
  "market-analysis": { title: "技术指标", group: "Crypto", route: "/indicators-page", layout: "analysis" },
  "market-structure": { title: "形态结构", group: "Crypto", route: "/structure-page", layout: "analysis" },
  "stock-analysis": { title: "技术指标", group: "美股", route: "/stocks/indicators", layout: "analysis" },
  "stock-structure": { title: "形态结构", group: "美股", route: "/stocks/structure", layout: "analysis" },
  "traditional-analysis": { title: "技术指标", group: "指数与黄金", route: "/traditional/indicators", layout: "analysis" },
  "traditional-structure": { title: "形态结构", group: "指数与黄金", route: "/traditional/structure", layout: "analysis" },
  "btc-derivatives": { title: "BTC 衍生品市场", group: "Crypto", route: "/btc-derivatives-page", layout: "analysis" },
  "ai-strategy": { title: "机会扫描", group: "Crypto", route: "/strategy-page", layout: "workbench" },
  "ashare-etf": { title: "A股 ETF", group: "配置", route: "/ashare-etf-page", layout: "workbench" },
  "gold-allocation": { title: "黄金配置", group: "配置", route: "/gold-allocation-page", layout: "workbench" },
  "knowledge-base": { title: "知识百科", group: "参考", route: "/knowledge-page", layout: "reference" },
  "trading-workspace": { title: "Crypto 工作区", group: "交易工作区", route: "/crypto", layout: "workbench" },
  "trading-workspace-traditional": { title: "指数与黄金", group: "交易工作区", route: "/traditional", layout: "workbench" },
  // P06：环境与事件合并页。
  "market-context": { title: "环境与事件", group: "研究", route: "/context", layout: "overview" },
};

let activeController = null;
const commands = createCommandRegistry();
let activeCommandScope = null;
let palette = null;
let activePageId = null;
let spaNavigationInFlight = false;
let routeEnterCleanupTimer = null;
let pageIdentityCleanupTimer = null;
// Serialize DOM/module initialization, keeping the latest navigation intent.
// Controllers with backgroundMount explicitly allow unmount during their
// initial data read; those requests must not hold this navigation queue.
let pendingSpaNavigation = null;
const assetLoadPromises = new Map();

function renderFatalPageError(title, detail, code) {
  const root = document.getElementById("page-root");
  if (!root) return;
  root.innerHTML = `
    <section class="card">
      <div class="section-head">
        <div>
          <p class="eyebrow">RENDER ERROR</p>
          <h2>${title}</h2>
        </div>
      </div>
      <div class="error-state">
        <p>${detail}</p>
        ${code ? `<small>错误类型：${code}</small>` : ""}
      </div>
    </section>
  `;
}

function normalizeController(result) {
  // Function-typed returns are legacy page exports. Some pages used to return
  // the render function itself, so calling the function during unmount would
  // render the old page again. Pages that need teardown should return the
  // explicit controller object shape below.
  if (typeof result === "function") {
    return {
      mount: async () => {},
      unmount: async () => {},
      pause: async () => {},
      resume: async () => {},
    };
  }
  if (result && typeof result === "object") {
    return {
      mount: typeof result.mount === "function" ? result.mount : async () => {},
      unmount: typeof result.unmount === "function" ? result.unmount : async () => {},
      pause: typeof result.pause === "function" ? result.pause : async () => {},
      resume: typeof result.resume === "function" ? result.resume : async () => {},
    };
  }
  return {
    mount: async () => {},
    unmount: async () => {},
    pause: async () => {},
    resume: async () => {},
  };
}

function ensureStylesheetOnce(href, key) {
  const existing = document.querySelector(`link[rel="stylesheet"][href*="${key}"]`);
  if (existing) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = href;
  document.head.appendChild(link);
}

function loadScriptOnce(src, globalName) {
  if (globalName && window[globalName]) return Promise.resolve();
  if (assetLoadPromises.has(src)) return assetLoadPromises.get(src);
  const promise = new Promise((resolve, reject) => {
    const existing = document.querySelector(`script[src="${src}"]`);
    if (existing) {
      existing.addEventListener("load", resolve, { once: true });
      existing.addEventListener("error", () => reject(new Error(`脚本加载失败：${src}`)), { once: true });
      if (globalName && window[globalName]) resolve();
      return;
    }
    const script = document.createElement("script");
    script.src = src;
    script.defer = true;
    script.onload = resolve;
    script.onerror = () => reject(new Error(`脚本加载失败：${src}`));
    document.head.appendChild(script);
  }).then(() => {
    if (globalName && !window[globalName]) {
      throw new Error(`脚本已加载，但 ${globalName} 不可用`);
    }
  });
  assetLoadPromises.set(src, promise);
  return promise;
}

async function ensureAssetsForPage(pageId) {
  if (pageId === "research-workbench") ensureStylesheetOnce(`/static/research.css${assetVersion}`, "research.css");
  if (
    pageId === "market-analysis" || pageId === "stock-analysis" || pageId === "traditional-analysis" ||
    pageId === "btc-derivatives" ||
    pageId === "gold-allocation" ||
    pageId === "ashare-etf" ||
    pageId === "cn-etf"
  ) {
    await loadScriptOnce(`/static/vendor/chart.umd.js${assetVersion}`, "Chart");
  }
}

function prefetchPage(pageId) {
  const loadModule = pageModules[pageId];
  if (!loadModule) return;
  // Navigation intent may warm code/assets only. Market reads belong to the
  // mounted page: even a GET can start source work when its cache is cold.
  void Promise.all([ensureAssetsForPage(pageId), loadModule()]).catch((error) => {
    console.debug("page:prefetch:skipped", pageId, error);
  });
}

function setActiveNavigation(pageId) {
  if (["gold-allocation", "ashare-etf", "knowledge-base"].includes(pageId)) setReferenceTools(true);
  document.querySelectorAll("[data-page-link]").forEach((link) => {
    const isActive = link.getAttribute("data-page-link") === pageId;
    link.classList.toggle("is-active", isActive);
    link.classList.remove("is-pending");
    if (isActive) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
}

function setReferenceTools(open) {
  const body = document.getElementById("reference-tools-body");
  if (!body) return;
  body.hidden = !open;
  setDisclosureState(document.querySelector('[data-shell-action="toggle-tools"]'), open);
}

function setPendingNavigation(pageId) {
  document.querySelectorAll("[data-page-link]").forEach((link) => {
    link.classList.toggle("is-pending", link.getAttribute("data-page-link") === pageId);
  });
}

function setDocumentTitleForPage(pageId) {
  const meta = PAGE_META[pageId] || { title: "Market Research Terminal", group: "研究", layout: "overview" };
  const title = meta.title;
  const heading = document.getElementById("app-page-title");
  if (heading) heading.textContent = title;
  const breadcrumb = document.getElementById("app-breadcrumb");
  if (breadcrumb) breadcrumb.textContent = meta.group;
  const marketTitle = pageId.endsWith("-analysis") || pageId.endsWith("-structure")
    ? `${meta.group} · ${title}` : title;
  document.title = `${marketTitle} | Market Research Terminal`;
  document.body.dataset.pageTitle = title;
  document.body.dataset.pageLayout = meta.layout;
  setActiveNavigation(pageId);
  updatePageContext();
}

function transitionInPageIdentity(animate) {
  const identity = document.querySelector(".app-page-identity");
  if (pageIdentityCleanupTimer) {
    clearTimeout(pageIdentityCleanupTimer);
    pageIdentityCleanupTimer = null;
  }
  identity?.classList.remove("is-route-entering");
  if (!animate || !identity) return;
  void identity.offsetWidth;
  identity.classList.add("is-route-entering");
  pageIdentityCleanupTimer = setTimeout(() => {
    identity.classList.remove("is-route-entering");
    pageIdentityCleanupTimer = null;
  }, 220);
}

const FOCUSABLE_SELECTOR = 'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])';
let shellReturnFocus = null;
let shellLayer = null;

function setShellPanel(panel, open, trigger = null, moveFocus = true) {
  if (panel !== "nav") return;
  const className = "is-nav-open";
  const target = document.getElementById("app-sidebar");
  const toggle = document.querySelector('[data-shell-action="open-nav"]');
  document.body.classList.toggle(className, open);
  target?.setAttribute("aria-hidden", open || matchMedia("(min-width: 1280px)").matches ? "false" : "true");
  toggle?.setAttribute("aria-expanded", open ? "true" : "false");
  if (open && target && !shellLayer) shellLayer = registerOverlay({ element: target, priority: LAYER.dialog, modal: true, close: () => closeShellPanels() });
  if (!open) { shellLayer?.destroy(); shellLayer = null; }
  if (open && moveFocus) {
    shellReturnFocus = trigger || document.activeElement;
    requestAnimationFrame(() => {
      // Initial drawer focus must not overwrite a newer user focus choice,
      // run after close, or steal focus from a subsequently opened overlay.
      if (!document.body.classList.contains(className) || !isTopOverlay(target)
        || target?.contains(document.activeElement)) return;
      target?.querySelector(FOCUSABLE_SELECTOR)?.focus();
    });
  } else if (shellReturnFocus instanceof HTMLElement) {
    if (moveFocus) shellReturnFocus.focus();
    shellReturnFocus = null;
  }
}

function closeShellPanels(moveFocus = true) {
  setShellPanel("nav", false, null, moveFocus);
}

function scrollPageToTop() {
  const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  window.scrollTo({ top: 0, behavior: reduceMotion ? "auto" : "smooth" });
  document.getElementById("page-root")?.focus({ preventScroll: true });
}

function installAppShell() {
  const tools = document.getElementById("reference-tools-toggle");
  if (tools) tools.innerHTML = renderDisclosureToggle({controls:"reference-tools-body",variant:"inline",
    expanded:!document.getElementById("reference-tools-body")?.hidden,
    expandLabel:"展开配置与参考",collapseLabel:"收起配置与参考",data:{shellAction:"toggle-tools"}});
  const icons = {
    workbench: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M15 9v11M6 16l3-3 3 2"/></svg>',
    overview: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M3.3 19a10 10 0 1 1 17.4 0M12 14l4-4M8 20h8"/><circle cx="12" cy="14" r="1"/></svg>',
    events: '<svg viewBox="0 0 24 24"><path d="M5 4h14v16H5zM8 8h8M8 12h8M8 16h5"/></svg>',
    calendar: '<svg viewBox="0 0 24 24"><path d="M5 6h14v14H5zM8 3v6M16 3v6M5 10h14"/></svg>',
    analysis: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M6 3v4m0 9v5M12 3v2m0 7v9M18 3v8m0 6v4"/><rect x="4" y="7" width="4" height="9"/><rect x="10" y="5" width="4" height="7"/><rect x="16" y="11" width="4" height="6"/></svg>',
    structure: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M5.7 16.1 9.3 6.9M11.5 6.3l7 6.4M18.1 14.5 6.9 17.5"/><circle cx="5" cy="18" r="2"/><circle cx="10" cy="5" r="2"/><circle cx="20" cy="14" r="2"/></svg>',
    derivatives: '<svg viewBox="0 0 24 24"><path d="M5 6h14M5 12h14M5 18h14M8 4v4M15 10v4M11 16v4"/></svg>',
    strategy: '<svg viewBox="0 0 24 24"><path d="M12 3v4M12 17v4M4 12h4M16 12h4M7 7l2 2M15 15l2 2M17 7l-2 2M9 15l-2 2M9 12a3 3 0 1 0 6 0 3 3 0 0 0-6 0"/></svg>',
    etf: '<svg viewBox="0 0 24 24"><path d="M4 19h16M6 16V9M11 16V5M16 16v-4M20 16V7"/></svg>',
    gold: '<svg viewBox="0 0 24 24"><path d="m7 8 3-4h4l3 4 3 11H4zM8 8h8M10 4l2 4 2-4"/></svg>',
    knowledge: '<svg viewBox="0 0 24 24"><path d="M5 4h10a4 4 0 0 1 4 4v12H9a4 4 0 0 0-4-4zM5 4v12M9 8h6M9 12h6"/></svg>',
  };
  document.querySelectorAll("[data-nav-icon]").forEach((slot) => {
    slot.innerHTML = icons[slot.getAttribute("data-nav-icon")] || "";
  });
  document.addEventListener("click", (event) => {
    const control = event.target instanceof Element ? event.target.closest("[data-shell-action]") : null;
    if (!control) return;
    const action = control.getAttribute("data-shell-action");
    if (action === "open-nav") setShellPanel("nav", true, control);
    if (action === "close-nav") setShellPanel("nav", false);
    if (action === "back-to-top") scrollPageToTop();
    if (action === "toggle-tools") setReferenceTools(document.getElementById("reference-tools-body")?.hidden);
    if (action === "toggle-sidebar") {
      if (matchMedia("(max-width: 1279px)").matches) {
        setShellPanel("nav", false);
      } else {
        const collapsed = document.body.classList.toggle("is-sidebar-collapsed");
        control.setAttribute("aria-expanded", collapsed ? "false" : "true");
        control.setAttribute("aria-label", collapsed ? "展开导航" : "收起导航");
      }
    }
  });
  document.addEventListener("keydown", (event) => {
    if (!isTopOverlay(document.getElementById("app-sidebar"))) return;
    if (event.key === "Escape") closeShellPanels();
    if (event.key !== "Tab") return;
    const openPanel = document.body.classList.contains("is-nav-open")
      ? document.getElementById("app-sidebar")
      : null;
    if (!openPanel) return;
    const focusable = [...openPanel.querySelectorAll(FOCUSABLE_SELECTOR)].filter((item) => item.offsetParent !== null);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });
}

/**
 * Wait for a CSS animation to finish on an element.
 * Returns a promise that resolves after `fallbackMs` if the element
 * has no running animations (or if reduced-motion is enabled).
 */
function awaitAnimationEnd(el, fallbackMs) {
  if (!el || !el.getAnimations) return Promise.resolve();
  const animations = el.getAnimations({ subtree: false });
  if (!animations.length) return Promise.resolve();
  return Promise.allSettled(animations.map((a) => a.finished)).then(() => {});
}

function clearRouteAnimationClasses(pageRoot) {
  if (routeEnterCleanupTimer) {
    clearTimeout(routeEnterCleanupTimer);
    routeEnterCleanupTimer = null;
  }
  pageRoot?.classList.remove("page-transition", "page-transition-out", "page-transition-skeleton");
}

async function transitionOutCurrentPage(pageRoot) {
  if (!pageRoot || pageRoot.childElementCount === 0) return;
  clearPageReveals(pageRoot);
  clearRouteAnimationClasses(pageRoot);
  pageRoot.classList.add("page-transition-out");
  await Promise.race([
    awaitAnimationEnd(pageRoot, 80),
    new Promise((resolve) => setTimeout(resolve, 120)),
  ]).catch(() => {});
}

function mountRouteSkeleton(pageRoot, pageMeta) {
  if (!pageRoot) return;
  clearRouteAnimationClasses(pageRoot);
  pageRoot.innerHTML = renderNavSkeleton(pageMeta);
  pageRoot.setAttribute("aria-busy", "true");
  pageRoot.classList.add("page-transition-skeleton");
}

function transitionInNewPage(pageRoot, animate) {
  if (!pageRoot) return;
  clearRouteAnimationClasses(pageRoot);
  pageRoot.setAttribute("aria-busy", "false");
  if (!animate || pageRoot.childElementCount === 0) return;
  // The route skeleton and real page are separate visual states. Forcing a
  // layout boundary here makes the freshly mounted page start at the first
  // enter frame instead of inheriting the skeleton's final opacity.
  void pageRoot.offsetWidth;
  pageRoot.classList.add("page-transition");
  revealStagger(pageRoot);
  routeEnterCleanupTimer = setTimeout(() => {
    pageRoot.classList.remove("page-transition");
    routeEnterCleanupTimer = null;
  }, 260);
}

async function boot() {
  const pageId = document.body.dataset.page;
  const loadModule = pageModules[pageId];
  if (!loadModule) return;
  const pageRoot = document.getElementById("page-root");
  const pageMeta = PAGE_META[pageId] || { title: document.body.dataset.pageTitle || "页面", layout: "overview" };
  const isRouteTransition = activePageId !== null && activePageId !== pageId;
  const previousController = activeController;
  activeCommandScope?.destroy();
  activeCommandScope = null;
  closeShellPanels(false);
  if (pageRoot) pageRoot.dataset.layout = pageMeta.layout;
  // §16.D — install Escape->blur on tooltip anchors once per SPA boot.
  bindTooltipEscape(document);

  // Route motion must start before module/asset loading. The old flow replaced
  // the page with a skeleton in navigateToPage(), so the exit animation was
  // accidentally applied to that skeleton instead of the visible old page.
  if (isRouteTransition) {
    await transitionOutCurrentPage(pageRoot);
    if (previousController) await previousController.unmount();
    activeController = null;
    mountRouteSkeleton(pageRoot, pageMeta);
    window.scrollTo({ top: 0, behavior: "instant" });
  } else if (pageRoot && pageRoot.childElementCount === 0) {
    // Initial page load gets a stable shell but deliberately skips route
    // motion; repeated entrance animation on every reload adds no information.
    mountRouteSkeleton(pageRoot, pageMeta);
  }
  setDocumentTitleForPage(pageId);
  transitionInPageIdentity(isRouteTransition);

  let module;
  try {
    await ensureAssetsForPage(pageId);
    module = await loadModule();
  } catch (error) {
    console.error("page:asset-or-module-load:error", pageId, error);
    renderFatalPageError(
      "页面资源加载失败",
      `当前页面所需的静态资源加载失败，请刷新或稍后重试。${error?.message ? `详情：${error.message}` : ""}`,
      "asset-or-module-load",
    );
    transitionInNewPage(pageRoot, isRouteTransition);
    return;
  }
  const renderPage =
    module.renderPage ||
    module.renderStructure ||
    module.renderAnalysis ||
    module.renderMonitoring ||
    module.renderMarketEvents ||
    module.renderMacroCalendar ||
    module.renderAlerts ||
    module.renderKnowledge ||
    module.renderAshareEtf ||
    module.renderGoldV5 ||
    module.renderBtcDerivatives ||
    module.renderStrategy;
  if (typeof renderPage !== "function") {
    console.error("page:render-missing", pageId);
    renderFatalPageError("页面入口缺失", "当前页面模块没有导出可执行的渲染函数。", "render-missing");
    return;
  }
  activePageId = pageId;
  let enteredMountedPage = false;
  const enterMountedPage = () => {
    if (enteredMountedPage) return;
    enteredMountedPage = true;
    transitionInNewPage(pageRoot, isRouteTransition);
  };
  pageRoot?.addEventListener("page:mounted", enterMountedPage);
  try {
    activeCommandScope = commands.createScope(pageId);
    const renderResult = await renderPage({ commands: activeCommandScope });
    activeController = normalizeController(renderResult);
    // Most legacy renderers perform their initial mount inside renderPage()
    // and return a teardown-only controller. Wrapper modules expose an
    // explicit mount() and opt into the second lifecycle step.
    if (renderResult && typeof renderResult.mount === "function") {
      const controller = activeController;
      const scope = activeCommandScope;
      if (renderResult.backgroundMount === true) {
        // Opt-in requires a synchronous teardown that aborts pending reads and
        // guards late page mutations. Never let an old mount rejection clear a
        // newer page's controller, commands, or content (including A→B→A).
        void Promise.resolve(controller.mount()).catch((error) => {
          if (activeController !== controller || activeCommandScope !== scope
              || document.body.dataset.page !== pageId || error?.name === "AbortError") return;
          console.error("page:mount:error", pageId, error);
          scope?.destroy();
          activeCommandScope = null;
          activeController = null;
          void Promise.resolve(controller.unmount()).catch((cleanupError) => {
            console.error("page:unmount:error", pageId, cleanupError);
          });
          renderFatalPageError("页面渲染失败", "页面初始化过程中出现运行时错误，请刷新或稍后重试。", "mount");
        });
      } else {
        await controller.mount();
      }
    }
    enterMountedPage();
  } catch (error) {
    console.error("page:render:error", pageId, error);
    activeCommandScope?.destroy();
    activeCommandScope = null;
    activeController = null;
    renderFatalPageError("页面渲染失败", "页面初始化过程中出现运行时错误，请刷新或稍后重试。", "render");
    enterMountedPage();
  } finally {
    pageRoot?.removeEventListener("page:mounted", enterMountedPage);
  }
}

const scheduleBoot = () => {
  // Initial boot uses this entry too: keep a click during module loading from
  // launching a second boot against the same root before a controller exists.
  spaNavigationInFlight = true;
  document.body.classList.add("is-page-loading");
  void boot().finally(() => {
    spaNavigationInFlight = false;
    document.body.classList.remove("is-page-loading");
    // Flush a navigation that was queued while this boot was in flight.
    if (pendingSpaNavigation) {
      const pending = pendingSpaNavigation;
      pendingSpaNavigation = null;
      if (pending.pageId === activePageId) {
        // The latest intent can be the page that just finished mounting.
        // Restore its URL only when a prior back/forward changed it.
        if (!pending.fromHistory && new URL(pending.href, location.href).href !== location.href) {
          window.history.pushState({ pageId: pending.pageId, href: pending.href }, "", pending.href);
        }
        setActiveNavigation(pending.pageId);
      } else if (pending.fromHistory) {
        navigateFromHistory(pending.pageId);
      } else {
        navigateToPage(pending.pageId, pending.href);
      }
    }
  });
};

function navigateToPage(pageId, href) {
  palette?.close({ restoreFocus: false });
  activeCommandScope?.destroy();
  spaNavigationInFlight = true;
  window.history.pushState({ pageId, href }, "", href);
  document.body.dataset.page = pageId;
  // Selection responds on the click frame while the topbar/content keep their
  // own motion cadence. The old page remains mounted until boot() completes
  // its short exit transition.
  setActiveNavigation(pageId);
  scheduleBoot();
}

function navigateFromHistory(pageId) {
  spaNavigationInFlight = true;
  document.body.dataset.page = pageId;
  setDocumentTitleForPage(pageId);
  scheduleBoot();
}

function requestNavigation(pageId, href = PAGE_META[pageId]?.route) {
  if (!PAGE_META[pageId] || !href) return;
  if (spaNavigationInFlight) {
    // The previous controller remains active until the target has mounted.
    // A click back to it is a new intent, not a click on the current target.
    // Conversely, clicking the target again cancels any queued detour.
    if (pageId === document.body.dataset.page) {
      if (new URL(href, location.href).href === location.href) {
        pendingSpaNavigation = null;
        setPendingNavigation(null);
      } else {
        pendingSpaNavigation = { pageId, href };
        setPendingNavigation(pageId);
      }
      return;
    }
    pendingSpaNavigation = { pageId, href };
    setPendingNavigation(pageId);
    return;
  }
  if (pageId === activePageId) return;
  navigateToPage(pageId, href);
}

function installSpaRouter() {
  if (!window.history || !window.history.pushState) return;
  document.addEventListener("pointerover", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const link = target.closest("[data-page-link]");
    const pageId = link?.getAttribute("data-page-link");
    if (pageId && pageId !== activePageId) prefetchPage(pageId);
  }, { passive: true });
  document.addEventListener("focusin", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const link = target.closest("[data-page-link]");
    const pageId = link?.getAttribute("data-page-link");
    if (pageId && pageId !== activePageId) prefetchPage(pageId);
  });
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented) return;
    if (event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const target = event.target;
    if (!(target instanceof Element)) return;
    const link = target.closest("[data-page-link]");
    if (!link) return;
    const pageId = link.getAttribute("data-page-link");
    if (!pageId || !pageModules[pageId]) return;
    if (activePageId === pageId && !spaNavigationInFlight) {
      event.preventDefault();
      return;
    }
    const href = link.getAttribute("href") || PAGE_META[pageId]?.route || `/${pageId}-page`;
    event.preventDefault();
    requestNavigation(pageId, href);
  });

  window.addEventListener("popstate", (event) => {
    const state = event.state;
    const pageId = (state && state.pageId) || document.body.dataset.page;
    if (!pageId || !pageModules[pageId]) return;
    if (spaNavigationInFlight) {
      // The browser already moved its history cursor. Queue the target
      // without pushState and let the current controller finish first.
      pendingSpaNavigation = { pageId, href: location.href, fromHistory: true };
      setPendingNavigation(pageId);
      return;
    }
    if (pageId === activePageId) return;
    // A queued nav click is moot once the user navigates via back/forward —
    // clear it so the boot finally doesn't bounce back to the stale target.
    pendingSpaNavigation = null;
    navigateFromHistory(pageId);
  });
}

document.addEventListener("visibilitychange", async () => {
  if (!activeController || !activePageId) return;
  if (document.hidden) {
    await activeController.pause();
    return;
  }
  await activeController.resume();
});

window.addEventListener("beforeunload", () => {
  activeCommandScope?.destroy();
  palette?.destroy();
  commands.destroy();
  if (activeController) {
    void activeController.unmount();
  }
});

installAppShell();
palette = mountCommandPalette({ registry: commands });
// Page navigation already has a persistent, structured sidebar. Repeating every
// route as a flat command list obscures the actions that are specific to the
// current workflow, so the palette is intentionally scoped to page actions.
if (!history.state?.pageId) history.replaceState({ ...history.state, pageId: document.body.dataset.page, href: location.href }, "", location.href);
installSpaRouter();
scheduleBoot();
