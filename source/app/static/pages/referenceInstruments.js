import { appState } from "../core/state.js";
import { referenceScopeFromUrl } from "./structureReading.js";

// The displayed ticker names the underlying. Requests always use the actual
// OKX spot instrument, never a US equity exchange ticker or a perpetual mark.
const groups = {
  market: {
    instruments: appState.instruments,
    structurePath: "/structure-page",
  },
  stock: {
    instruments: [
      { id: "xmu-usdt", code: "MU", name: "美光科技", priceKind: "last" },
      { id: "xwdc-usdt", code: "WDC", name: "西部数据", priceKind: "last" },
      { id: "xamd-usdt", code: "AMD", name: "超威半导体", priceKind: "last" },
      { id: "xnvda-usdt", code: "NVDA", name: "英伟达", priceKind: "last" },
      { id: "xant-usdt", code: "ANT", name: "Anthropic", priceKind: "last" },
    ],
    structurePath: "/stocks/structure",
  },
  traditional: {
    instruments: [
      { id: "xqqq-usdt", code: "XQQQ", priceKind: "last", name: "QQQ 代币 · OKX 现货" },
      { id: "xaut-usdt", code: "XAUT", priceKind: "last", name: "黄金代币 · OKX 现货" },
    ],
    structurePath: "/traditional/structure",
  },
};

export const REFERENCE_TIMEFRAMES = ["1h", "4h", "1d", "1w", "1M"];
const legacyInstrument = appState.selectedInstrumentId;

// Resolve on every mount: ESM modules survive SPA navigation between all six pages.
export function referenceState(pageId, search) {
  const group = pageId.split("-")[0];
  const { instruments, structurePath } = groups[group];
  const key = (name) => group === "market" ? name : `${group}.${name}`;
  const read = (name) => {
    try { return localStorage.getItem(key(name)); } catch { return null; }
  };
  const write = (name, value) => {
    try { localStorage.setItem(key(name), value); } catch { /* Storage may be disabled. */ }
  };
  const requested = referenceScopeFromUrl(search, instruments, REFERENCE_TIMEFRAMES);
  if (new URLSearchParams(search).has("instrument") && !requested.selectedInstrumentId) {
    delete requested.selectedTimeframe;
  }
  const remembered = read("terminal.instrument_id") ||
    (group === "traditional" ? legacyInstrument : null);
  const timeframe = read("terminal.timeframe");
  const view = read("terminal.view_window");
  const state = {
    group, instruments, read, write,
    selectedInstrumentId: instruments.find(item => item.id === remembered)?.id || instruments[0].id,
    selectedTimeframe: REFERENCE_TIMEFRAMES.includes(timeframe) ? timeframe : "1d",
    selectedViewWindow: ["short", "default", "long"].includes(view) ? view : "default",
    ...requested,
    get instrument() { return instruments.find(item => item.id === state.selectedInstrumentId); },
    get structureHref() {
      const query = new URLSearchParams({ instrument: state.selectedInstrumentId, timeframe: state.selectedTimeframe });
      return `${structurePath}?${query}`;
    },
    persist() {
      // The events page persists the entire shared preference object when
      // toggling translation. Keep its Crypto fields current for that write.
      if (group === "market") {
        appState.selectedInstrumentId = state.selectedInstrumentId;
        appState.selectedTimeframe = state.selectedTimeframe;
        appState.selectedViewWindow = state.selectedViewWindow;
      }
      write("terminal.instrument_id", state.selectedInstrumentId);
      write("terminal.timeframe", state.selectedTimeframe);
      write("terminal.view_window", state.selectedViewWindow);
    },
  };
  if (requested.selectedInstrumentId || requested.selectedTimeframe) state.persist();
  return state;
}

export function persistReferenceSelection(state) {
  state.persist();
  // Keep an existing deep link in sync so reload cannot undo a manual switch.
  const url = new URL(window.location.href);
  if (!url.searchParams.has("instrument") && !url.searchParams.has("timeframe")) return;
  url.searchParams.set("instrument", state.selectedInstrumentId);
  url.searchParams.set("timeframe", state.selectedTimeframe);
  window.history.replaceState({ ...window.history.state, href: url.href }, "", url);
}

export function checkReferenceInstrument(bundle, instrumentId) {
  // Older snapshots can omit IDs. An explicit disagreement is never reusable.
  const mismatch = row => row?.instrument_id && row.instrument_id !== instrumentId;
  if (mismatch(bundle) || mismatch(bundle?.snapshot) || bundle?.candles?.some(mismatch)
      || mismatch(bundle?.higher_timeframe) || mismatch(bundle?.higher_timeframe?.snapshot)
      || bundle?.higher_timeframe?.candles?.some(mismatch)) {
    throw new Error("返回数据与当前标的不一致");
  }
}

// Task receipts and candle presence alone are insufficient to render a chart.
// Legacy published windows may omit individual identity fields. Reject any
// explicit mismatch, including a mixed candle series or a lagging snapshot.
export function chartWindowReady(bundle, timeframe) {
  const period = value => value === "1M" ? "30d" : value;
  const matches = row => !row?.timeframe || period(row.timeframe) === period(timeframe);
  return Array.isArray(bundle?.candles) && bundle.candles.length > 0
    && ["ready", "fresh"].includes(bundle.status ?? bundle.cache_state)
    && ["ready", "fresh"].includes(bundle.cache_state ?? "fresh")
    && (bundle.freshness_state ?? "fresh") === "fresh"
    && !bundle.is_stale && !bundle.refresh_enqueued
    && matches(bundle) && matches(bundle.snapshot) && bundle.candles.every(matches);
}
