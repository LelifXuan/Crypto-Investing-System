// Product-specific contract readouts; unavailable and retained facts stay distinct.
import { perpetualQuoteVerified, knownPerpetual, futuresQuoteCurrency, hasUsdAmount, quoteNumber, nativeOiRetained } from "./futuresQuote.js";
const html = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
const finite = (value) => value !== null && value !== undefined && value !== "" && typeof value !== "boolean" && Number.isFinite(Number(value));
const utc = (value) => Number.isFinite(Date.parse(value)) ? new Date(value).toISOString().replace("T", " ").slice(0, 16) + " UTC" : "";

export function renderContractTables(rows, { open = false, money, percent, venueLabel }) {
  if (!rows.length) return "";
  const groups = [
    { id: "perpetual", label: "永续", rows: rows.filter((row) => !row.expiry) },
    { id: "future", label: "交割", rows: rows.filter((row) => row.expiry) },
  ].filter((group) => group.rows.length);
  const comparison = (row) => {
    const value = row.oi_comparison;
    if (!value || value.formula_version !== "native-oi-sampled-24h.v1"
      || value.decision_use !== "descriptive_contract_only"
      || String(value.provider).toLowerCase() !== String(row.exchange).toLowerCase()
      || String(value.instrument).toUpperCase() !== String(row.instrument).toUpperCase()
      || nativeOiRetained(row) || !finite(value.change_pct)) return null;
    const span = Date.parse(value.end_at) - Date.parse(value.start_at);
    return Number.isFinite(span) && Math.abs(span - 86400000) <= 900000 ? value : null;
  };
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
  const cell = (row, field, label, formatter) => {
    const value = field === "open_interest_quote" && !perpetualQuoteVerified(row) || field === "oi_change_pct" && row.retained_fields?.open_interest_usd ? null : row[field];
    const retained = row.retained_fields?.[field];
    const state = !finite(value) ? "unavailable" : retained ? "stale" : "ready";
    const clock = row.field_timestamps?.[field];
    const observed = clock ? `${row.field_clock_basis?.[field] === "received" ? "采集 " : ""}${utc(clock)}` : "";
    const deribitReference = field === "basis_pct" && row.field_sources?.index_price === "btc_index[btc_usd].result.index_price";
    const reference = field === "basis_pct" && row.field_sources?.basis_pct === "meta_and_contexts.assetCtxs.(markPx-oraclePx)/oraclePx" ? "相对预言机 · " : "";
    const title = state === "unavailable" ? `${label}暂不可用` : deribitReference ? `${state === "stale" ? "旧值 · " : ""}Deribit BTC/USD 指数 ${finite(row.index_price) ? money(row.index_price) : ""} · 标记 ${utc(clock)} · 指数采集 ${utc(row.field_timestamps?.index_price)}` : state === "stale" ? `${reference}旧值 · ${observed || `采集 ${utc(retained)}`}` : `${reference}${observed}`;
    return `<td data-futures-field="${field}" data-field-state="${state}"${title ? ` title="${html(title)}"` : ""}>${formatter(state === "unavailable" ? null : value)}</td>`;
  };
  const tables = groups.map((group) => {
    // Don't advertise a historical comparison until at least one actual pair exists.
    const changes = group.rows.some((row) => comparison(row));
    const funding = group.id === "perpetual";
    return `<section class="btc-futures-product" data-futures-product="${group.id}">
      ${groups.length > 1 ? `<h3>${group.label}</h3>` : ""}
      <div class="btc-table-wrap"><table class="btc-table" aria-label="${group.label}合约">
        <thead><tr><th>交易所 / 合约</th><th>标记价</th><th>${group.rows.some((row) => !hasUsdAmount(row)) ? "持仓量 / 金额" : "OI（USD）"}</th>${changes ? "<th>持仓量变化</th>" : ""}${funding ? "<th>资金费率</th>" : ""}<th>基差</th></tr></thead>
        <tbody>${group.rows.map((row) => {
          const quote = futuresQuoteCurrency(row);
          const native = (!knownPerpetual(row) || perpetualQuoteVerified(row)) && finite(row.native_open_interest) && ["BTC", "USD", "contracts"].includes(row.native_oi_unit);
          const oiField = !hasUsdAmount(row) && perpetualQuoteVerified(row) && finite(row.open_interest_quote) ? "open_interest_quote" : hasUsdAmount(row) && finite(row.open_interest_usd) ? "open_interest_usd" : native ? "native_open_interest" : hasUsdAmount(row) ? "open_interest_usd" : "open_interest_quote";
          const oiMoney = (value) => value == null ? "—" : oiField === "native_open_interest" ? quoteNumber(value, row.native_oi_unit === "contracts" ? "张" : row.native_oi_unit) : oiField === "open_interest_quote" ? quoteNumber(value, quote) : money(value);
          const price = (value) => value == null ? "—" : quote === "USD" ? money(value) : quoteNumber(value, quote);
          const fields = ["mark_price", oiField, "basis_pct", ...(funding ? ["funding_rate"] : [])];
          const stale = fields.some((field) => row.retained_fields?.[field] && finite(row[field]));
          const missing = fields.every((field) => !finite(row[field]));
          return `<tr><td><strong>${html(venueLabel(row.exchange))}</strong><small>${html(row.instrument)}</small>${stale || missing ? `<small class="btc-futures-availability">${stale ? "含旧值" : "暂不可用"}</small>` : ""}</td>
            ${cell(row, "mark_price", "标记价", price)}${cell(row, oiField, "持仓", oiMoney)}
            ${changes ? oiChangeCell(row) : ""}
            ${funding ? cell(row, "funding_rate", "资金费率", (value) => fundingValue(row, value)) : ""}
            ${cell(row, "basis_pct", "基差", percent)}</tr>`;
        }).join("")}</tbody>
      </table></div>
    </section>`;
  }).join("");
  return `<details class="btc-futures-details" data-futures-details ${open ? "open" : ""}>
    <summary>合约明细 <span>${rows.length} 个合约</span></summary>${tables}
  </details>`;
}
