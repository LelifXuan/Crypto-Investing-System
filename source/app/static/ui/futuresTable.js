// Show only current contract facts. A retained input is never a display fallback.
import { perpetualQuoteVerified, knownPerpetual, futuresQuoteCurrency, hasUsdAmount, quoteNumber, nativeOiRetained } from "./futuresQuote.js";
const html = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
const finite = (value) => value !== null && value !== undefined && value !== "" && typeof value !== "boolean" && Number.isFinite(Number(value));
const utc = (value) => Number.isFinite(Date.parse(value)) ? new Date(value).toISOString().replace("T", " ").slice(0, 16) + " UTC" : "";

export function renderContractTables(rows, { open = false, money, percent, venueLabel }) {
  const current = (row, field) => {
    const retained = row.retained_fields || {};
    if (retained[field] || !finite(row[field])) return false;
    if (field === "basis_pct" && (retained.mark_price || retained.index_price)) return false;
    if (field === "open_interest_quote" && !perpetualQuoteVerified(row)) return false;
    return field !== "native_open_interest" || !nativeOiRetained(row);
  };
  const oiFieldFor = (row) => {
    const amount = hasUsdAmount(row) ? "open_interest_usd" : "open_interest_quote";
    if (current(row,amount)) return amount;
    // A venue may publish a current native quantity even when the derived
    // notional is unavailable. Never mix an older amount into the readout.
    return (!knownPerpetual(row) || perpetualQuoteVerified(row)) &&
      current(row,"native_open_interest") && ["BTC", "USD", "contracts"].includes(row.native_oi_unit)
      ? "native_open_interest" : amount;
  };
  const comparison = (row) => {
    const value = row.oi_comparison;
    if (!value || value.formula_version !== "native-oi-sampled-24h.v1"
      || value.decision_use !== "descriptive_contract_only"
      || String(value.provider).toLowerCase() !== String(row.exchange).toLowerCase()
      || String(value.instrument).toUpperCase() !== String(row.instrument).toUpperCase()
      || row.retained_fields?.oi_comparison || nativeOiRetained(row) || !finite(value.change_pct)) return null;
    const span = Date.parse(value.end_at) - Date.parse(value.start_at);
    return Number.isFinite(span) && Math.abs(span - 86400000) <= 900000 ? value : null;
  };
  rows = rows.filter(row => {
    if (row.status === "stale" || row.snapshot_state === "stale") return false;
    if (!Object.keys(row.retained_fields || {}).length) return true;
    return current(row,"mark_price") || current(row,oiFieldFor(row)) || current(row,"basis_pct") ||
      (!row.expiry && current(row,"funding_rate")) || comparison(row);
  });
  if (!rows.length) return "";
  const groups = [
    { id: "perpetual", label: "永续", rows: rows.filter((row) => !row.expiry) },
    { id: "future", label: "交割", rows: rows.filter((row) => row.expiry) },
  ].filter((group) => group.rows.length);
  const oiChangeCell = (row) => {
    const value = comparison(row);
    if (!value) return '<td data-futures-field="oi_comparison" data-field-state="unavailable">—</td>';
    const minutes = Math.round((Date.parse(value.end_at) - Date.parse(value.start_at)) / 60000);
    const duration = `${Math.floor(minutes / 60)}h${minutes % 60 ? `${minutes % 60}m` : ""}`;
    const basis = value.clock_basis === "received" ? "采集时间" : "来源时间";
    const title = `${utc(value.start_at)} 至 ${utc(value.end_at)} · ${value.unit} · ${basis}`;
    return `<td data-futures-field="oi_comparison" data-field-state="ready" title="${html(title)}"><span data-oi-change-value>${percent(value.change_pct)}</span><span class="btc-oi-window">${duration}</span></td>`;
  };
  const fundingValue = (row, value) => {
    if (!finite(value)) return percent(null, 8);
    const minutes = row.funding_period_minutes;
    const period = Number.isInteger(minutes) && minutes > 0 && minutes <= 1440 ? (minutes % 60 === 0 ? `${minutes / 60}h` : `${minutes}m`) : null;
    const kind = row.funding_rate_kind;
    const label = !period ? "周期未确认" : kind === "accumulated" ? `${period}累计` : kind === "next_period" ? `${period}已定` : kind === "current_period" ? `/${period}` : `${period}口径未确认`;
    return `<span data-funding-value>${percent(value, 8)}</span><span class="btc-funding-period">${label}</span>`;
  };
  const cell = (row, field, formatter) => {
    if (!current(row,field)) return `<td data-futures-field="${field}" data-field-state="unavailable">—</td>`;
    const clock = row.field_timestamps?.[field];
    const observed = clock ? `${row.field_clock_basis?.[field] === "received" ? "采集 " : ""}${utc(clock)}` : "";
    const deribitReference = field === "basis_pct" && row.field_sources?.index_price === "btc_index[btc_usd].result.index_price";
    const reference = field === "basis_pct" && row.field_sources?.basis_pct === "meta_and_contexts.assetCtxs.(markPx-oraclePx)/oraclePx" ? "相对预言机 · " : "";
    const title = deribitReference
      ? `Deribit BTC/USD 指数 ${finite(row.index_price) ? money(row.index_price) : ""} · 标记 ${utc(clock)} · 指数采集 ${utc(row.field_timestamps?.index_price)}`
      : `${reference}${observed}`;
    return `<td data-futures-field="${field}" data-field-state="ready"${title ? ` title="${html(title)}"` : ""}>${formatter(row[field])}</td>`;
  };
  const tables = groups.map((group) => {
    // Don't advertise a historical comparison until at least one actual pair exists.
    const changes = group.rows.some((row) => comparison(row));
    const funding = group.id === "perpetual";
    return `<section class="btc-futures-product" data-futures-product="${group.id}">
      ${groups.length > 1 ? `<h3>${group.label}</h3>` : ""}
      <div class="btc-table-wrap"><table class="btc-table" aria-label="${group.label}合约">
        <thead><tr><th>交易所 / 合约</th><th>标记价</th><th>${group.rows.some((row) => oiFieldFor(row) !== "open_interest_usd") ? "持仓量 / 金额" : "OI（USD）"}</th>${changes ? "<th>持仓量变化</th>" : ""}${funding ? "<th>资金费率</th>" : ""}<th>基差</th></tr></thead>
        <tbody>${group.rows.map((row) => {
          const quote = futuresQuoteCurrency(row);
          const oiField = oiFieldFor(row);
          const oiMoney = (value) => value == null ? "—" : oiField === "native_open_interest" ? quoteNumber(value, row.native_oi_unit === "contracts" ? "张" : row.native_oi_unit) : oiField === "open_interest_quote" ? quoteNumber(value, quote) : money(value);
          const price = (value) => value == null ? "—" : quote === "USD" ? money(value) : quoteNumber(value, quote);
          return `<tr><td><strong>${html(venueLabel(row.exchange))}</strong><small>${html(row.instrument)}</small></td>
            ${cell(row, "mark_price", price)}${cell(row, oiField, oiMoney)}
            ${changes ? oiChangeCell(row) : ""}
            ${funding ? cell(row, "funding_rate", (value) => fundingValue(row, value)) : ""}
            ${cell(row, "basis_pct", percent)}</tr>`;
        }).join("")}</tbody>
      </table></div>
    </section>`;
  }).join("");
  return `<details class="btc-futures-details" data-futures-details ${open ? "open" : ""}>
    <summary>合约明细 <span>${rows.length} 个合约</span></summary>${tables}
  </details>`;
}
