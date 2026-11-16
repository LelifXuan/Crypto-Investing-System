// Presentation only. The caller supplies the already validated frozen reading;
// no direction, lifecycle, boundary or confidence is calculated here.
import { escapeHtml } from "../core/dom.js";
import { macroNumber } from "../pages/research/macro_release_context.js";

const metricNames = { macd_dif: "DIF", macd_histogram: "柱值", rsi14: "RSI" };
const kinds = { none: "—", regular_bullish: "底背离", regular_bearish: "顶背离",
  hidden_bullish: "隐藏底背离", hidden_bearish: "隐藏顶背离" };
const text = value => escapeHtml(value ?? "");
const utc = value => value == null ? "—" : new Date(value).toISOString().slice(0, 19).replace("T", " ");
const section = (label, body) => body ? `<section class="reference-reading-section"><h4>${text(label)}</h4>${body}</section>` : "";
const prose = value => (value || "").split(/。(?!\s*；)/u).map(value => value.trim()).filter(Boolean)
  .map(value => `<p>${text(value)}。</p>`).join("");

function metricTable(event) {
  if (!event?.metrics?.length) return "";
  return `<table class="reference-metrics"><thead><tr><th>指标</th><th>前锚点</th><th>后锚点</th><th>配对</th></tr></thead><tbody>${event.metrics.map(metric =>
    `<tr><th scope="row">${text(metricNames[metric.name] || metric.name)}</th><td>${text(macroNumber(metric.first))}</td><td>${text(macroNumber(metric.second))}</td><td>${text(kinds[metric.kind] || "—")}</td></tr>`
  ).join("")}</tbody></table>`;
}

function waveTable(event) {
  const histogram = event?.histogram;
  if (!histogram || histogram.area_kind === "none") return "";
  return `<p class="reference-reading-caption">完整柱面积</p><table class="reference-metrics"><thead><tr><th>波段</th><th>根数</th><th>面积</th><th>每根均值</th></tr></thead><tbody>${[
    ["前波", histogram.first_wave], ["后波", histogram.second_wave],
  ].filter(([, wave]) => wave).map(([label, wave]) => `<tr><th scope="row">${label}</th><td>${text(wave.bars)}</td><td>${text(macroNumber(wave.area_abs))}</td><td>${text(macroNumber(wave.mean_abs))}</td></tr>`).join("")}</tbody></table>`;
}

export function referencePresentationHTML({ scope, label, value, row, presentation, summary, retained, expanded }) {
  const base = presentation?.base || row;
  const frame = value?.divergences?.[scope.timeframe === "1d" ? "daily" : "four_hour"];
  const event = base?.eventId ? frame?.events?.find(event => event.event_id === base.eventId) : null;
  const features = base?.features?.join("、") || summary;
  const stage = base?.stage === "candidate" ? "锚点待确认"
    : base?.stage === "watching" ? "等待收盘验证"
      : base?.stage === "price_confirmed" ? (base.holding ? "已越过验证位" : "已回到验证位内") : "";
  const status = retained || (base?.status === "last_known" ? "上次证据" : "");
  const lead = base?.summary && base.summary !== "—" ? base.summary : "";
  const levels = event ? `<dl class="reference-levels"><div><dt>验证位</dt><dd>${text(macroNumber(base.validation))}</dd></div><div><dt>失效位</dt><dd>${text(macroNumber(base.invalidation))}</dd></div></dl>` : "";
  const contacts = base?.contacts?.length ? `<h5>形成位置</h5><ul class="reference-contacts">${base.contacts.map(contact => `<li>${text(contact)}</li>`).join("")}</ul>` : "";
  const filtered = base?.filtered ? `<p class="reference-reading-caption">VEGAS仍过滤该方向</p>` : "";
  const closed = value?.data?.prices?.find(price => price.series.timeframe === scope.timeframe)?.snapshot?.analysis?.event_time_ms;
  const clocks = [
    ...(event ? [["锚点确认", event.formed_close_ms], ["首次价格验证", event.confirmation_close_ms]] : []),
    ["证据收盘", closed], ["核验截止", value?.data?.generated_at],
  ];
  const href = `/research-page?${new URLSearchParams(scope)}`;
  const background = section("周线背景", prose(presentation?.weekly));
  const changes = section("本次变化", prose(presentation?.change));
  return `<details class="reference-reading"${expanded ? " open" : ""}>
    <summary class="reference-reading-summary">
      <span class="reference-reading-identity"><b>同源背离</b><span>${text(label)}</span>${status ? `<small class="reference-reading-status">${text(status.trim().replace(/ ·$/, ""))}</small>` : ""}</span>
      <span class="reference-reading-overview"><strong>${text(features)}</strong>${stage ? `<span>${text(stage)}</span>` : ""}</span>
      <svg class="reference-reading-chevron" viewBox="0 0 16 16" aria-hidden="true"><path d="m4 6 4 4 4-4"/></svg>
    </summary>
    <div class="reference-reading-body">
      ${lead ? `<p class="reference-reading-lead">${text(lead)}</p>` : ""}
      <div class="reference-reading-grid">
        ${section("价位与触位", levels + filtered + contacts)}
        ${section("指标配对", metricTable(event) + waveTable(event) + (event ? '<p class="reference-reading-caption">柱形比较截至锚点形成时</p>' : ""))}
        ${background || changes ? `<div class="reference-reading-context">${background}${changes}</div>` : ""}
      </div>
      <footer class="reference-reading-footer">
        ${value ? `<dl class="reference-reading-clocks">${clocks.map(([label, at]) => `<div><dt>${label} · UTC</dt><dd>${text(utc(at))}</dd></div>`).join("")}</dl>` : ""}
        ${value?.status === "partial" ? `<p class="reference-reading-caption">部分背景未齐</p>` : ""}
        <a data-page-link="research-workbench" href="${text(href)}">在研究工作台核验同一市场</a>
      </footer>
    </div>
  </details>`;
}
