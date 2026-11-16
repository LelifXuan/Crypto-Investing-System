// Snapshot comparisons only. No directional vote or historical flow is inferred.
import { perpetualQuoteVerified, futuresOiCurrency, hasUsdAmount } from "./futuresQuote.js";
const venueNames = { binance_futures: "Binance", binance: "Binance", bitget: "Bitget", bybit: "Bybit", deribit: "Deribit", hyperliquid: "Hyperliquid", okx: "OKX" };
const colors = ["var(--accent)", "var(--series-ema-90)", "var(--series-ema-long-deep)", "var(--series-price)"];
const html = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
const finite = (value) => value === null || value === undefined || (typeof value === "string" && !value.trim()) || typeof value === "boolean" ? null : Number.isFinite(Number(value)) ? Number(value) : null;
const pct = (value) => `${(value * 100).toLocaleString("zh-CN", { maximumFractionDigits: 2 })}%`;
const compact = (value) => `$${value.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 2 })}`;
export const futuresVenueLabel = (value) => venueNames[String(value).toLowerCase()] || String(value || "未知平台");

export function buildFuturesVisualModel(rows = [], asOf = null) {
  const groups = new Map();
  for (const row of rows) {
    const key = `${String(row.exchange || "").trim().toLowerCase()}:${String(row.instrument || "").trim().toUpperCase()}`;
    if (!row.exchange || !row.instrument) continue;
    groups.set(key, [...(groups.get(key) || []), row]);
  }
  const selected = [];
  for (const group of groups.values()) {
    const clock = (row) => Number.isFinite(Date.parse(row.timestamp)) ? Date.parse(row.timestamp) : -Infinity;
    const latest = Math.max(...group.map(clock));
    const candidates = group.filter((row) => clock(row) === latest);
    const signature = (row) => JSON.stringify([row.open_interest_usd, row.open_interest_quote, row.quote_currency, row.oi_currency, row.input_contract_version, row.expiry, row.basis_pct, row.normalization_version, row.retained_fields?.open_interest_usd, row.retained_fields?.open_interest_quote, row.retained_fields?.basis_pct]);
    // Equal-clock conflicts are not resolved by whichever row happens to arrive first.
    if (candidates.every((row) => signature(row) === signature(candidates[0]))) selected.push(candidates[0]);
  }
  const currencies = new Map();
  for (const group of groups.values()) {
    for (const row of group.filter((item) => !item.expiry)) {
      const currency = futuresOiCurrency(row);
      if (!currencies.has(currency)) currencies.set(currency, { currency, expected: new Set(), venues: new Map() });
      currencies.get(currency).expected.add(row.exchange.trim().toLowerCase());
    }
  }
  const perpetuals = selected.filter((row) => !row.expiry);
  for (const row of perpetuals) {
    const currency = futuresOiCurrency(row);
    const field = hasUsdAmount(row) ? "open_interest_usd" : "open_interest_quote";
    const value = finite(row[field]);
    if ((!hasUsdAmount(row) && !perpetualQuoteVerified(row)) || row.retained_fields?.[field] || row.normalization_version !== "futures-oi.v2" || value === null || value < 0) continue;
    const key = row.exchange.trim().toLowerCase();
    const venues = currencies.get(currency).venues;
    venues.set(key, (venues.get(key) || 0) + value);
  }
  const oiGroups = [...currencies.values()].map(({ currency, expected, venues }) => {
    const oi = [...venues].map(([venue, value]) => ({ venue, value })).sort((a, b) => b.value - a.value || a.venue.localeCompare(b.venue));
    return { currency, oi, total: oi.reduce((sum, row) => sum + row.value, 0), expectedVenues: expected.size };
  }).sort((a, b) => a.currency.localeCompare(b.currency));
  const { oi = [], total = 0 } = oiGroups.find((group) => group.currency === "USD") || {};
  const timestamp = Date.parse(asOf);
  const snapshotDay = Number.isFinite(timestamp) ? new Date(timestamp).toISOString().slice(0, 10) : null;
  const terms = selected.flatMap((row) => {
    const expiry = /^\d{4}-\d{2}-\d{2}$/.test(row.expiry || "") ? row.expiry : null;
    const time = expiry ? Date.parse(`${expiry}T00:00:00Z`) : NaN;
    const basis = finite(row.basis_pct);
    if (row.retained_fields?.basis_pct || !expiry || !Number.isFinite(time) || new Date(time).toISOString().slice(0, 10) !== expiry || basis === null || (snapshotDay && expiry < snapshotDay)) return [];
    return [{ venue: row.exchange.trim().toLowerCase(), instrument: row.instrument, expiry, time, basis }];
  }).sort((a, b) => a.time - b.time || a.venue.localeCompare(b.venue) || a.instrument.localeCompare(b.instrument));
  const expectedVenues = [...groups.values()].flat().filter((row) => !row.expiry);
  return { oi, total, oiGroups, perpetualVenueCount: new Set(expectedVenues.map((row) => row.exchange.trim().toLowerCase())).size, terms };
}

function renderOi(model) {
  if (!model.oiGroups.some((group) => group.oi.length)) return "";
  return `<article class="btc-futures-visual-card" data-futures-view="oi"><header><h3>永续持仓分布</h3></header>${model.oiGroups.map((group) => {
    const max = Math.max(...group.oi.map((row) => row.value), 1);
    const amount = (value) => group.currency === "USD" ? compact(value) : `${value.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 2 })} ${html(group.currency)}`;
    return `<section class="btc-futures-currency-group" data-oi-currency="${html(group.currency)}">
      <small>${html(group.currency)} 名义金额 · 已覆盖 ${group.oi.length}/${group.expectedVenues} 家平台</small>
      <div class="btc-futures-total"><strong>${group.oi.length ? amount(group.total) : "—"}</strong></div>
      <div class="btc-futures-oi-list">${group.oi.map((row) => `
        <div class="btc-futures-oi-row" data-oi-provider="${html(row.venue)}" data-oi-value="${row.value}"${group.currency === "USD" ? ` data-oi-usd="${row.value}"` : ""}>
          <div><b>${html(futuresVenueLabel(row.venue))}</b><span>${amount(row.value)}${group.total > 0 ? `<small>${pct(row.value / group.total)}</small>` : ""}</span></div>
          ${group.oi.length > 1 ? `<div class="btc-futures-oi-track" aria-hidden="true"><i style="width:${row.value / max * 100}%"></i></div>` : ""}
        </div>`).join("")}</div></section>`;
  }).join("")}</article>`;
}

function basisSeries(terms) {
  const providers = [...new Set(terms.map((point) => point.venue))].sort();
  return providers.map((venue, index) => ({ venue, color: colors[index % colors.length], points: terms.filter((p) => p.venue === venue) }));
}

function renderBasisSvg(terms, width = 640, height = 240) {
  const series = basisSeries(terms);
  let plot = "";
  if (terms.length > 1) {
    const left = 54, right = width - 24, top = 22, bottom = height - 38;
    const start = terms[0].time, end = terms.at(-1).time;
    const low = Math.min(0, ...terms.map((p) => p.basis)), high = Math.max(0, ...terms.map((p) => p.basis));
    const pad = Math.max((high - low) * 0.12, 0.0001);
    const x = (value) => start === end ? (left + right) / 2 : left + (value - start) / (end - start) * (right - left);
    const y = (value) => bottom - (value - low + pad) / (high - low + pad * 2) * (bottom - top);
    const ticks = [low, (low + high) / 2, high].filter((v, index, all) => all.indexOf(v) === index && (v === 0 || Math.abs(y(v) - y(0)) >= 18));
    const grids = ticks.map((v) => `<line x1="${left}" x2="${right}" y1="${y(v)}" y2="${y(v)}" class="btc-futures-grid-line"/><text x="${left - 8}" y="${y(v) + 4}" text-anchor="end">${pct(v)}</text>`).join("");
    const dateTicks = start === end ? [start] : width < 480 ? [start, end] : [start, start + (end - start) / 3, start + (end - start) * 2 / 3, end];
    const dates = dateTicks.map((value, index) => `<text x="${x(value)}" y="${bottom + 26}" text-anchor="${index === 0 ? "start" : index === dateTicks.length - 1 ? "end" : "middle"}">${new Date(value).toISOString().slice(0, 10)}</text>`).join("");
    const marks = series.map(({ color, points }) => {
      // Duplicate maturities can represent different products. Draw their points
      // without inventing one continuous curve through those different contracts.
      const continuous = points.length > 1 && new Set(points.map((p) => p.time)).size === points.length;
      return `<g style="color:${color}">${continuous ? `<polyline points="${points.map((p) => `${x(p.time)},${y(p.basis)}`).join(" ")}"/>` : ""}${points.map((p) => `<circle cx="${x(p.time)}" cy="${y(p.basis)}" r="3.5" data-basis-contract="${html(p.instrument)}" data-basis-value="${p.basis}"><title>${html(futuresVenueLabel(p.venue))} · ${html(p.expiry)} · ${pct(p.basis)}</title></circle>`).join("")}</g>`;
    }).join("");
    plot = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="交割期货到期日与基差对照">
      <desc>${terms.map((p) => html(`${futuresVenueLabel(p.venue)} ${p.instrument} ${p.expiry} ${pct(p.basis)}`)).join("；")}</desc>
      ${grids}<line x1="${left}" x2="${right}" y1="${y(0)}" y2="${y(0)}" class="btc-futures-zero-line"/>${ticks.includes(0) ? "" : `<text x="${left - 8}" y="${y(0) + 4}" text-anchor="end">0%</text>`}${marks}${dates}
    </svg>`;
  }
  return plot;
}

function renderBasis(terms) {
  if (!terms.length) return "";
  const series = basisSeries(terms);
  const plot = terms.length > 1 ? `<div class="btc-futures-basis-plot">${renderBasisSvg(terms)}</div>` : "";
  return `<article class="btc-futures-visual-card" data-futures-view="basis">
    <header><h3>交割期货期限基差</h3><small>到期日（UTC） · 相对现货指数，非年化</small></header>${plot}
    <div class="btc-futures-basis-key">${series.map(({ venue, color, points }) => `<div><b style="--basis-color:${color}">${html(futuresVenueLabel(venue))}</b><span>${html(points[0].expiry)} <strong>${pct(points[0].basis)}</strong>${points.length > 1 ? ` <span class="btc-futures-connector">至</span> ${html(points.at(-1).expiry)} <strong>${pct(points.at(-1).basis)}</strong>` : ""}</span></div>`).join("")}</div>
  </article>`;
}

export function renderFuturesEvidence(rows, asOf) {
  const model = buildFuturesVisualModel(rows, asOf);
  if (!model.oiGroups.some((group) => group.oi.length) && !model.terms.length) return '<p class="btc-futures-empty">当前快照暂无可绘制的永续持仓或交割基差。</p>';
  return `<div class="btc-futures-evidence">${renderOi(model)}${renderBasis(model.terms)}</div>`;
}

export function mountFuturesEvidence(root, rows, asOf, signal) {
  const host = root?.querySelector(".btc-futures-basis-plot");
  if (!host || signal?.aborted) return;
  const { terms } = buildFuturesVisualModel(rows, asOf);
  let lastSize = "";
  const redraw = () => {
    if (signal?.aborted || !host.isConnected) return;
    const width = Math.round(host.getBoundingClientRect().width);
    const height = Math.round(host.getBoundingClientRect().height);
    const size = `${width}:${height}`;
    if (width < 280 || height < 240 || size === lastSize) return;
    lastSize = size;
    host.innerHTML = renderBasisSvg(terms, width, height);
  };
  const observer = new ResizeObserver(redraw);
  observer.observe(host);
  signal?.addEventListener("abort", () => observer.disconnect(), { once: true });
  redraw();
}
