import { skeletonPhaseStyle } from "../../core/dom.js";
import { waitForPrecomputeTask } from "../../core/precompute.js";
import { api } from "../../core/api.js";
import { isRetiredCryptoInstrument } from "../../core/state.js";
import { ensureContextStyles } from "./styles.js";
import { declarePageDataState } from "../../core/shellHealth.js";
import { observations, observationGroups, pendingGroup, newsHtml, timelineHtml } from "./evidence.js?v=context-news-20261215";
import { createNewsTranslation, missingSegments } from "./newsTranslation.js";

export async function renderPage() {
  await ensureContextStyles();
  let destroyed = false, paused = false, controller = null, epoch = 0, timer = null;
  const pending = new Set();
  const state = { context: null, macro: null, news: null, errors: new Set() };
  const translation = createNewsTranslation(render);
  let newsTimer = null;
  const clearNewsTimer = () => { clearTimeout(newsTimer); newsTimer = null; };
  const clearTimer = () => { if (timer !== null) clearTimeout(timer); timer = null; };
  let drawer;
  let drawerGroup = null;
  function syncDrawer(root) {
    const card = root.querySelector(`[data-mc-group="${drawerGroup}"]`);
    const template = card?.querySelector("template");
    if (!template) { drawer.querySelector(".mc-drawer-body").replaceChildren(); drawer.close(); return; }
    drawer.querySelector("h2").textContent = card.querySelector("h3").textContent;
    const body = drawer.querySelector(".mc-drawer-body");
    if (body.innerHTML !== template.innerHTML) body.replaceChildren(template.content.cloneNode(true));
  }
  function mountDrawer(root) {
    root.innerHTML = `<div class="mc-root"></div>
      <dialog id="mc-observation-drawer" class="mc-group mc-drawer" aria-labelledby="mc-drawer-title">
        <header class="mc-drawer-head"><h2 id="mc-drawer-title"></h2>
          <button class="mc-drawer-close" type="button" data-mc-drawer-close autofocus>关闭</button></header>
        <div class="mc-drawer-body" tabindex="0" role="region" aria-labelledby="mc-drawer-title"></div>
      </dialog>`;
    drawer = root.querySelector(".mc-drawer");
    root.querySelector(".mc-root").addEventListener("click", event => {
      const trigger = event.target.closest("button.mc-more[data-mc-fold]");
      if (!trigger) return;
      drawerGroup = trigger.dataset.mcFold;
      syncDrawer(root);
      drawer.showModal();
      drawer.querySelector(".mc-drawer-body").scrollTop = 0;
    });
    drawer.querySelector("[data-mc-drawer-close]").addEventListener("click", () => drawer.close());
    drawer.addEventListener("click", event => {
      if (event.target !== drawer) return;
      const { left, right, top, bottom } = drawer.getBoundingClientRect();
      if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) drawer.close();
    });
    drawer.addEventListener("close", () => {
      if (drawer.open) return;
      if (!destroyed && !paused) root.querySelector(`[data-mc-fold="${drawerGroup}"]`)?.focus({ preventScroll: true });
      drawerGroup = null;
    });
  }
  function render() {
    const root = document.getElementById("page-root");
    if (!root || destroyed || paused) return;
    if (!drawer?.isConnected) mountDrawer(root);
    const expanded = new Set([...root.querySelectorAll("details[data-mc-news-id][open]")].map(el => el.dataset.mcNewsId));
    const calendar = root.querySelector(".mc-timeline-window");
    const calendarScroll = calendar?.scrollTop || 0;
    const calendarFocused = calendar && calendar === document.activeElement;
    const newsWindow = root.querySelector(".mc-news-window");
    const scroll = newsWindow?.scrollTop || 0;
    const newsFocus = newsWindow?.contains(document.activeElement);
    const focusedStory = newsFocus ? document.activeElement.closest("details")?.dataset.mcNewsId : null;
    const linkFocused = newsFocus && document.activeElement.matches("a");
    const names = { context: "事件日历", macro: "宏观读数", news: "市场动态" };
    const hasValues = observations(state.macro).length > 0;
    const phase = skeletonPhaseStyle();
    const waiting = key => pending.has(key) && state[key] === null;
    root.querySelector(".mc-root").innerHTML = `
      <header class="mc-head"><h2>环境与事件</h2><div class="mc-sources" aria-live="polite">
        ${Object.entries(names).map(([key, label]) => `<span data-mc-source="${key}">${label} · ${pending.has(key) ? "读取中" : state.errors.has(key) ? "暂不可用" : "已读取"}</span>`).join("")}
        <button type="button" data-mc-retry ${pending.size ? "disabled" : ""}>刷新</button></div></header>
      <div class="mc-observations" data-current-observations>${observationGroups(state.macro, waiting("macro") ? phase : null)}</div>
      <div class="mc-events-grid">
        ${waiting("context") ? pendingGroup(names.context, phase) : timelineHtml(state.context?.event_timeline, { failed: state.errors.has("context") })}
        ${waiting("news") ? pendingGroup(names.news, phase) : newsHtml(state.news, { failed: state.errors.has("news"), translation })}
      </div>
    `;
    if (drawer.open) syncDrawer(root);
    else if (!hasValues) drawer.querySelector(".mc-drawer-body").replaceChildren();
    const nextCalendar = root.querySelector(".mc-timeline-window");
    if (nextCalendar) {
      nextCalendar.scrollTop = calendarScroll;
      if (calendarFocused) nextCalendar.focus({ preventScroll: true });
    }
    const nextWindow = root.querySelector(".mc-news-window");
    if (nextWindow) {
      let focusTarget = nextWindow;
      for (const story of nextWindow.querySelectorAll("details[data-mc-news-id]")) {
        story.open = expanded.has(story.dataset.mcNewsId);
        if (story.dataset.mcNewsId === focusedStory) {
          focusTarget = (linkFocused && story.open && story.querySelector("a")) || story.querySelector("summary");
        }
      }
      nextWindow.scrollTop = scroll;
      if (newsFocus) focusTarget.focus({ preventScroll: true });
    }
    root.querySelector("[data-mc-retry]")?.addEventListener("click", () => void load());
    declarePageDataState(state.errors.size || (!pending.size && !hasValues && !state.news?.length)
      ? "degraded" : null);
  }
  function onPageInteraction(event) {
    if (!event.isTrusted || destroyed || paused || controller?.signal.aborted || !event.target.closest?.("#page-root")) return;
    if (translation.state === "activate" || (translation.state === "failed" && event.target.closest("[data-mc-translate]"))) {
      // Translator activation can replace the summary before the browser toggles it.
      // Commit this disclosure first so the translated list restores the user's click.
      const headline = event.target.closest("details[data-mc-news-id] > summary");
      if (headline) {
        event.preventDefault();
        const story = headline.parentElement;
        story.open = !story.open;
      }
      void translation.run(state.news, controller.signal, true);
    }
  }
  // Follow only this publication. A slow macro job must not restart news
  // translation or block the calendar. Task completion alone is not data.
  async function readMacro(generation, signal, failures = 0) {
    const active = () => generation === epoch && !destroyed && !paused && !signal.aborted;
    const read = () => api.getMacroOverview({ signal, force: true });
    if (!active()) return;
    try {
      let payload = await read();
      if (!active()) return;
      if (payload?.freshness_state !== "fresh" && payload?.refresh_task_key) {
        state.macro = null;
        pending.add("macro");
        render();
        await waitForPrecomputeTask(payload.refresh_task_key, {
          signal, intervalMs: 1500, maxAttempts: 20, waitForCompletion: true,
        });
        if (!active()) return;
        payload = await read();
      }
      if (!active()) return;
      if (!observations(payload).length) throw new Error("macro_unavailable");
      state.macro = payload;
      state.errors.delete("macro");
      failures = 0;
    } catch {
      if (!active()) return;
      state.macro = null;
      state.errors.add("macro");
      failures += 1;
    }
    pending.delete("macro");
    render();
    // Never animate during backoff. Only recheck the macro source.
    const delay = failures ? Math.min(120000, 5000 * 2 ** (failures - 1)) : 300000;
    timer = setTimeout(() => void readMacro(generation, signal, failures), delay);
  }
  async function load() {
    if (destroyed || paused) return;
    clearTimer();
    clearNewsTimer();
    controller?.abort();
    translation.reset();
    controller = new AbortController();
    const signal = controller.signal, generation = ++epoch;
    state.macro = null;
    state.errors.clear();
    for (const key of ["context", "macro", "news"]) pending.add(key);
    render();
    void readMacro(generation, signal);
    const url = new URL(window.location.href);
    const instrument = url.searchParams.get("instrument");
    const query = new URLSearchParams({ instrument_id: !instrument || isRetiredCryptoInstrument(instrument) ? "btc-usdt-perp" : instrument,
      horizon: url.searchParams.get("horizon") || "weekly", include_full_timeline: "true" });
    const requests = {
      context: async () => {
        const response = await fetch(`/api/v1/trading-workspace/context?${query}`, {
          signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]), cache: "no-store",
        });
        if (!response.ok) throw new Error("context_unavailable");
        const payload = await response.json();
        const timeline = payload?.event_timeline;
        if (!Array.isArray(timeline?.all_events ?? timeline?.summary_events)) throw new Error("context_invalid");
        return payload;
      },
      news: async () => {
        const payload = await api.getMarketEvents(12, true, { signal, force: true });
        const items = Array.isArray(payload) ? payload : payload?.items;
        if (!Array.isArray(items)) throw new Error("news_response_invalid");
        return items;
      },
    };
    await Promise.allSettled(Object.entries(requests).map(async ([key, request]) => {
      try {
        const payload = await request();
        if (generation !== epoch || destroyed || paused || signal.aborted) return;
        state[key] = payload;
        state.errors.delete(key);
        if (key === "news") void translation.run(payload, signal);
      } catch (error) {
        if (generation !== epoch || destroyed || paused || signal.aborted) return;
        state.errors.add(key);
      }
      pending.delete(key);
      render();
    }));
    if (generation !== epoch || destroyed || paused || signal.aborted) return;
    // Read back queued server translations without refreshing the calendar or macro panels.
    function watchTranslations(attempt) {
      if (attempt >= 6 || !state.news?.some(item => missingSegments(item).length
          && [undefined, "pending", "queued"].includes(item.payload_json?.translation_status))) return;
      newsTimer = setTimeout(async () => {
        try {
          const items = await requests.news();
          if (signal.aborted) return;
          state.news = items;
          state.errors.delete("news");
        } catch {
          if (signal.aborted) return;
          state.errors.add("news");
        }
        render();
        watchTranslations(attempt + 1);
      }, Math.min(30000, 3000 * (attempt + 1)));
    }
    watchTranslations(0);
  }
  return {
    backgroundMount: true,
    async mount() { document.addEventListener("click", onPageInteraction); await load(); },
    async unmount() { document.removeEventListener("click", onPageInteraction); destroyed = true; drawer?.close(); epoch++; clearTimer(); clearNewsTimer(); controller?.abort(); declarePageDataState(null); },
    pause() { paused = true; drawer?.close(); epoch++; clearTimer(); clearNewsTimer(); controller?.abort(); },
    resume() { paused = false; void load(); },
  };
}
