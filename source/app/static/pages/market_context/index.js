import { api } from "../../core/api.js";
import { ensureContextStyles } from "./styles.js";
import { declarePageDataState } from "../../core/shellHealth.js";
import { observations, observationGroups, newsHtml, timelineHtml } from "./evidence.js?v=context-evidence-20261119";

export async function renderPage() {
  ensureContextStyles();
  let destroyed = false, paused = false, controller = null, epoch = 0, timer = null;
  const finishedJobs = new Set();
  const state = { context: null, macro: null, news: null, reading: true, errors: new Set() };
  const clearTimer = () => { if (timer !== null) clearTimeout(timer); timer = null; };
  function render() {
    const root = document.getElementById("page-root");
    if (!root || destroyed || paused) return;
    const expanded = [...root.querySelectorAll("details[open]")].map(el => el.dataset.mcFold);
    const names = { context: "事件日历", macro: "宏观读数", news: "市场动态" };
    const hasValues = observations(state.macro).length > 0;
    root.innerHTML = `<div class="mc-root">
      <header class="mc-head"><h2>环境与事件</h2><div class="mc-sources" aria-live="polite">
        ${Object.entries(names).map(([key, label]) => `<span data-mc-source="${key}">${label} · ${state.errors.has(key) ? "读取失败" : state[key] !== null ? "已读取" : "读取中"}</span>`).join("")}
        ${state.reading ? "" : '<button type="button" data-mc-retry>重新读取</button>'}</div></header>
      <div class="mc-observations" data-current-observations>${observationGroups(state.macro)}</div>
      <div class="mc-events-grid">${timelineHtml(state.context?.event_timeline, { failed: state.errors.has("context") })}${newsHtml(state.news, { failed: state.errors.has("news") })}</div>
    </div>`;
    for (const el of root.querySelectorAll("details")) el.open = expanded.includes(el.dataset.mcFold);
    root.querySelector("[data-mc-retry]")?.addEventListener("click", () => void load());
    declarePageDataState(state.errors.size ? "degraded" : hasValues || state.news?.length ? null
      : state.reading ? null : "degraded");
  }
  function watchJob(key, generation, signal) {
    if (!key || finishedJobs.has(key) || destroyed || paused || signal.aborted) return;
    clearTimer();
    timer = setTimeout(async () => {
      timer = null;
      if (generation !== epoch || destroyed || paused || signal.aborted) return;
      try {
        const task = await api.getTaskStatus(key, { signal, force: true });
        if (generation !== epoch || destroyed || paused || signal.aborted) return;
        if (["queued", "running"].includes(task.status)) watchJob(key, generation, signal);
        else {
          finishedJobs.add(key);
          if (task.status === "completed") await load();
          else { state.errors.add("macro"); render(); }
        }
      } catch (error) {
        if (!signal.aborted && generation === epoch) { state.errors.add("macro"); render(); }
      }
    }, 1500);
  }
  async function load() {
    if (destroyed || paused) return;
    clearTimer();
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal, generation = ++epoch;
    state.reading = true;
    render();
    const url = new URL(window.location.href);
    const query = new URLSearchParams({ instrument_id: url.searchParams.get("instrument") || "btc-usdt-perp",
      horizon: url.searchParams.get("horizon") || "weekly", include_full_timeline: "true" });
    const requests = {
      context: async () => {
        const response = await fetch(`/api/v1/trading-workspace/context?${query}`, { signal, cache: "no-store" });
        if (!response.ok) throw new Error("context_unavailable");
        return response.json();
      },
      macro: () => api.getMacroOverview({ signal, force: true }),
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
        if (key === "macro" && !observations(payload).length && observations(state.macro).length) {
          state.errors.add(key);
          return;
        }
        state[key] = payload;
        state.errors.delete(key);
      } catch (error) {
        if (generation !== epoch || destroyed || paused || signal.aborted) return;
        state.errors.add(key);
      }
      render();
    }));
    if (generation !== epoch || destroyed || paused || signal.aborted) return;
    state.reading = false;
    render();
    if (!state.errors.has("macro")) watchJob(state.macro?.refresh_task_key, generation, signal);
  }
  return {
    async mount() { await load(); },
    async unmount() { destroyed = true; epoch++; clearTimer(); controller?.abort(); declarePageDataState(null); },
    pause() { paused = true; epoch++; clearTimer(); controller?.abort(); },
    resume() { paused = false; void load(); },
  };
}
