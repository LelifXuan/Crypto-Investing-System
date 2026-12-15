// Load the optional research view independently of the price/structure paint.
// One controller belongs to a single mounted page, including during SPA reuse.
export function flowReference(host, signal) {
  let selection;
  let dispose;
  const shortcut = document.querySelector("[data-flow-jump]");
  const equity = equityReference(signal);
  function open() {
    const toggle = host?.querySelector("[data-flow-toggle]");
    if (!toggle) return;
    if (toggle.getAttribute("aria-expanded") === "false") toggle.click();
    toggle.focus({ preventScroll: true });
    host.scrollIntoView({ block: "start" });
  }
  shortcut?.addEventListener("click", open, { signal });
  signal.addEventListener("abort", () => dispose?.(), { once: true });
  return (state) => {
    const instrumentId = state.selectedInstrumentId;
    equity(instrumentId, state.selectedTimeframe);
    const timeframe = state.selectedTimeframe;
    const key = instrumentId + ":" + timeframe;
    if (!host || selection === key || signal.aborted) return;
    selection = key;
    if (shortcut) shortcut.disabled = true;
    dispose?.();
    import("./orderFlow.js").then(({ mountOrderFlow }) => {
      if (!signal.aborted && selection === key && host.isConnected) {
        dispose = mountOrderFlow(host, { instrumentId, timeframe });
        if (shortcut) shortcut.disabled = false;
      }
    }).catch(() => {
      if (signal.aborted || selection !== key) return;
      host.textContent = "订单流组件暂不可用，其他图表可继续查看。";
      selection = undefined;
    });
  };
}

// Cash equity sessions are independent of the selected token timeframe.
// Do not load the extra module, let alone providers, until explicitly opened.
function equityReference(signal) {
  const button = document.querySelector("[data-equity-jump]");
  const host = document.getElementById("equity-flows");
  if (!button || !host) return () => {};
  let instrument, timeframe, dispose, replaying, revision = 0;
  function hide() {
    revision++;
    dispose?.();
    dispose = null;
    host.replaceChildren();
    host.hidden = true;
    button.setAttribute("aria-expanded", "false");
  }
  async function show(jump, replay) {
    dispose?.();
    dispose = null;
    replaying = Boolean(replay?.at);
    const token = ++revision;
    button.setAttribute("aria-expanded", "true");
    host.hidden = false;
    host.textContent = "正在读取原股资金…";
    if (jump) host.scrollIntoView({ block: "start", behavior: "instant" });
    try {
      const { mountEquityFlow } = await import("./equityFlow.js");
      if (token !== revision || signal.aborted || !host.isConnected) return;
      dispose = mountEquityFlow(host, instrument, () => {
        hide();
        button.focus();
      }, jump, replay, next => show(true, next));
    } catch {
      if (token === revision) host.textContent = "原股资金组件暂不可用，请收起后重试。";
    }
  }
  document.getElementById("page-root").addEventListener("click", e => {
    const anchor = e.target.closest("[data-flow-cutoff]");
    if (!anchor || anchor.dataset.flowStock !== instrument) return;
    void show(true, { at: anchor.dataset.flowCutoff, context: anchor.dataset.flowContext });
  }, { signal });
  button.addEventListener("click", () => {
    if (host.hidden) void show(true);
    else hide();
  }, { signal });
  signal.addEventListener("abort", hide, { once: true });
  return (next, period) => {
    const periodChanged = timeframe !== period;
    timeframe = period;
    if (instrument === next) {
      if (periodChanged && replaying && !host.hidden) hide();
      return;
    }
    instrument = next;
    if (host.hidden) return;
    const wasReplay = replaying;
    hide();
    if (wasReplay) return;
    void show(false);
  };
}
