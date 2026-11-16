// Explicit v1/v2 contracts use their frozen v23/v24 entry points.
import { requestJson } from "../core/api.js";
import { researchReading } from "../pages/research/reading_v23.js";
import { researchReading as evolvedReading } from "../pages/research/reading_v24.js";
import { matchesEvolutionPrices } from "../pages/research/evolution_reads.js";
import { matchesDivergencePrices } from "../pages/research/divergence_reads.js";
import { macroMicros } from "../pages/research/macro_release_context.js";
import { referencePresentationHTML } from "./researchReferencePresentation.js";

const supported = new Set(["BTC", "ETH", "HYPE", "OKB"]);
const periods = { "4h": "4H", "1d": "日线" };

export function referenceScope({ instrumentId, timeframe }) {
  // These legacy IDs identify USDT perpetuals. Never silently substitute SPOT.
  const match = /^(btc|eth|hype|okb)-usdt-perp$/.exec(instrumentId || "");
  return match && periods[timeframe]
    ? { asset: match[1].toUpperCase(), product: "SWAP", timeframe }
    : null;
}

export function researchScopeFromSearch(search) {
  const params = new URLSearchParams(search);
  const asset = params.get("asset"), product = params.get("product"), timeframe = params.get("timeframe");
  return {
    ...(supported.has(asset) ? { asset } : {}),
    ...(["SPOT", "SWAP"].includes(product) ? { product } : {}),
    ...(periods[timeframe] ? { timeframe } : {}),
  };
}

function resolveReference(value, scope) {
  const evolved=value?.schema_version==='research-reference-divergence-v2';
  if (!scope || !["research-reference-divergence-v1","research-reference-divergence-v2"].includes(value?.schema_version)
    || value.asset !== scope.asset || value.product !== scope.product
    || value.data?.product !== scope.product || macroMicros(value.data.generated_at) === null
    || !Array.isArray(value.data.prices) || value.data.prices.length !== 2) {
    throw new Error("Research reference scope mismatch");
  }
  const prices = value.data.prices;
  if (prices.some((p, i) => p.series?.asset !== scope.asset || p.series?.product !== scope.product
    || p.series.timeframe !== ["1d", "4h"][i] || p.refresh != null
    || p.snapshot && ["asset", "product", "timeframe", "provider", "quote", "bar_timezone"]
      .some(k => p.snapshot.analysis?.series?.[k] !== p.series[k]))) {
    throw new Error("Research reference price mismatch");
  }
  const four = prices[1].snapshot;
  if (!value.divergences) return null;
  if (!matchesDivergencePrices(value.divergences, { ...scope, prices })
    || macroMicros(value.divergences.as_of) !== macroMicros(value.data.generated_at)) {
    throw new Error("Research reference divergence mismatch");
  }
  const state = {
    ...scope, data: value.data, divergences: { current: value.divergences },
    observations: { snapshot_id: four.snapshot_id, as_of: value.data.generated_at, weekly_context: value.weekly_context },
    observationsError: value.errors?.includes("research_reference_weekly_unreadable"),
  };
  if(evolved){
    if(value.reading_version!=='research-reading-v24')throw new Error('Reference reading version mismatch');
    if(value.divergence_evolution&&!matchesEvolutionPrices(value.divergence_evolution,{...scope,prices},value.data.generated_at))throw new Error('Reference evolution mismatch');
    state.divergenceEvolution=value.divergence_evolution;
    state.divergenceEvolutionError=value.errors?.includes('research_reference_evolution_unreadable')||false;
    const reading=evolvedReading(state),row=reading.divergenceContext[scope.timeframe==='1d'?'daily':'fourHour'];
    const addition=reading.divergenceEvolutionContext,selected=addition[scope.timeframe==='1d'?'daily':'fourHour'];
    return {row:{...row,summary:[row.summary==='—'?'':row.summary,addition.focus,row.eventId?'':selected.notice].filter(Boolean).join(' ')||'—',details:[row.details==='—'?'':row.details,selected.weeklySummary,selected.changeSummary].filter(Boolean).join(' ')||'—'},presentation:{base:row,weekly:selected.weeklySummary,change:selected.changeSummary}};
  }
  // Use the entry point as well as its detector: forcing availability to
  // "published" would wrongly revive weekly direction on stale price inputs.
  const row = researchReading(state).divergenceContext[scope.timeframe === "1d" ? "daily" : "fourHour"];
  return {row,presentation:{base:row,weekly:"",change:""}};
}

export function referenceReading(value, scope) {
  return resolveReference(value, scope)?.row || null;
}

export function mountResearchDivergence({ root, anchor, signal, selection, api = requestJson }) {
  let controller = null, generation = 0, scope = null, key = "", value = null;
  let row = null, presentation = null, failed = false, expanded = false, pending = false;
  const currentKey = () => JSON.stringify(referenceScope(selection()));
  function render() {
    if (signal.aborted || !root?.isConnected) return;
    const target = root.querySelector(anchor);
    if (!target) return;
    let host = root.querySelector("[data-research-reference]");
    if (!host) {
      host = document.createElement("div");
      host.className = "research-reference-observation section-summary";
      host.dataset.researchReference = "";
      target.insertAdjacentElement("afterend", host);
    }
    if (key && currentKey() !== key) { host.replaceChildren(); return; }
    host.dataset.referenceState = failed ? (row ? "last_known" : "unavailable") : pending ? "reading" : row?.status || "unavailable";
    host.dataset.referenceScope = scope ? `${scope.asset}:${scope.product}:${scope.timeframe}` : "unsupported";
    if (!scope) {
      host.textContent = "同源背离：本资产或周期尚未接入研究观察。";
      return;
    }
    const label = `${scope.asset} · OKX 合约 · ${periods[scope.timeframe]}`;
    const summary = row?.summary && row.summary !== "—" ? row.summary
      : pending ? "正在读取已发布观察"
        : row?.status !== "unknown" && row ? `${row.status === "last_known" ? "上次证据 · " : ""}暂无仍有效的背离配对` : "同源观察暂不可用";
    const retained = failed && row ? "上次证据 · 本次读取失败 · " : pending && row ? "上次证据 · 正在核验 · " : "";
    const focused = host.querySelector("summary") === document.activeElement;
    host.innerHTML = referencePresentationHTML({scope,label,value,row,presentation,summary,retained,expanded});
    if (focused) host.querySelector("summary")?.focus({preventScroll:true});
    host.querySelector("details").addEventListener("toggle", event => { expanded = event.target.open; }, { signal });
  }
  function clear() {
    generation += 1;
    controller?.abort();
    controller = null;
    key = ""; scope = null; value = null; row = null; presentation = null; failed = false; pending = false;
    root?.querySelector("[data-research-reference]")?.replaceChildren();
  }
  async function update({ force = false } = {}) {
    if (signal.aborted) return;
    const next = referenceScope(selection()), nextKey = JSON.stringify(next);
    if (!force && key === nextKey && (pending || value)) { render(); return; }
    controller?.abort();
    const token = ++generation;
    if (key !== nextKey) { value = null; row = null; presentation = null; expanded = false; }
    scope = next; key = nextKey; failed = false; pending = Boolean(next);
    render();
    if (!scope) return;
    const request = new AbortController();
    controller = request;
    const current = () => !signal.aborted && !request.signal.aborted && token === generation && currentKey() === nextKey;
    try {
      const response = await api(`/research/reference-divergence-evolution/${scope.asset}`, {
        params: { product: scope.product }, signal: request.signal, force: true, ttl: 0,
        // The optional archive projection shares a cold backend with the
        // primary page. It may finish after the generic GET budget; navigation
        // still aborts immediately through the same request signal.
        timeoutMs: 20000,
      });
      if (!current()) return;
      const resolved = resolveReference(response, scope);
      // A response with a different root and missing projection must clear the
      // old interpretation. Only transport failure can retain the old root.
      value = response; row = resolved?.row || null; presentation = resolved?.presentation || null;
    } catch (error) {
      if (!current() || error?.name === "AbortError") return;
      failed = true;
    } finally {
      if (current()) { pending = false; controller = null; render(); }
    }
  }
  signal.addEventListener("abort", clear, { once: true });
  return { update, render, clear };
}
