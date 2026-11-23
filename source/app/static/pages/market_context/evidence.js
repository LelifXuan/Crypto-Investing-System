// Current observations and news do not become point-in-time decision inputs.
export function esc(value) {
  return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
export function clock(value) {
  if (!value) return "";
  // SQLite UTC datetimes can arrive without an offset; browser local time
  // must not move a midnight observation into the previous UTC date.
  const raw = String(value);
  const wire = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(raw)
    && !/(?:Z|[+-]\d{2}:\d{2})$/i.test(raw) ? `${raw.replace(" ", "T")}Z` : raw;
  const time = new Date(wire);
  return Number.isNaN(time.getTime()) ? "" : `${time.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}
const GROUPS = [
  ["liquidity_rates", "利率与流动性", ["rates_policy", "liquidity_credit", "fed_operations"]],
  ["inflation_labor", "通胀与就业", ["inflation", "growth_labor"]],
  ["risk_appetite", "风险偏好与跨资产", ["cross_asset_confirmation"]],
];
const INVALID = new Set(["missing", "pending", "pending_release", "unavailable", "unavailable_placeholder",
  "auth_missing", "source_error", "source_unavailable", "disabled", "not_configured", "parser_error"]);
export function observations(overview) {
  return (overview?.layers || []).flatMap(layer => layer.indicators || []).filter(item =>
    !INVALID.has(item.status) && item.value_num !== null && item.value_num !== undefined
    && item.value_num !== "" && typeof item.value_num !== "boolean" && Number.isFinite(Number(item.value_num)));
}
function observationRow(item) {
  const value = Number(item.value_num).toLocaleString("zh-CN", { maximumFractionDigits: 4 });
  const date = clock(item.observation_ts).slice(0, 10);
  const stale = item.status === "stale" || item.status === "cached";
  return `<li data-observation="${esc(item.indicator_key)}">
    <span class="mc-key">${esc(item.display_label || item.label)}</span>
    <span class="mc-val">${esc(value)}${item.unit ? `<small> ${esc(item.unit)}</small>` : ""}</span>
    <span class="mc-src">${esc(item.source_provider)}${stale ? " · 旧读数" : ""}</span>
    ${date ? `<time class="mc-time" title="数据所属日期">${esc(date)}</time>` : ""}</li>`;
}
export function observationGroups(overview) {
  const visible = new Set(observations(overview));
  return GROUPS.map(([id, title, layers]) => {
    const seen = new Set();
    const items = (overview?.layers || []).filter(layer => layers.includes(layer.layer_key))
      .flatMap(layer => layer.indicators || []).filter(item => {
        if (!visible.has(item) || seen.has(item.indicator_key)) return false;
        seen.add(item.indicator_key); return true;
      });
    return `<section class="mc-group" data-mc-group="${id}"><h3>${title}</h3>
      ${items.length ? `<ul>${items.slice(0, 6).map(observationRow).join("")}</ul>
        ${items.length > 6 ? `<details data-mc-fold="${id}"><summary>其余 ${items.length - 6} 项</summary>
          <ul>${items.slice(6).map(observationRow).join("")}</ul></details>` : ""}`
        : '<p class="mc-empty">本组暂无有效观测。</p>'}</section>`;
  }).join("");
}
function safeLink(value) {
  try { const url = new URL(value); return ["https:", "http:"].includes(url.protocol) ? url.href : ""; }
  catch { return ""; }
}
export function newsHtml(news, { failed = false } = {}) {
  const items = Array.isArray(news) ? news : [];
  return `<section class="mc-group mc-news" data-mc-group="news"><h3>市场动态</h3>
    ${items.length ? `<ul>${items.map(item => {
      const payload = item.payload_json || {};
      const title = payload.translated_title || item.title || "";
      const summary = payload.translated_summary || item.summary || "";
      const href = safeLink(payload.url || payload.link || payload.source_url);
      return `<li><article><h4>${href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(title)}</a>` : esc(title)}</h4>
        ${summary ? `<p>${esc(summary)}</p>` : ""}<footer>${esc(item.source)} · ${esc(clock(item.ts_event))}</footer></article></li>`;
    }).join("")}</ul>` : `<p class="mc-empty">${failed
      ? "市场动态读取失败，未能确认当前是否有新闻；可点上方「重新读取」重试。"
      : "已读取，窗口内暂无新闻记录。"}</p>`}</section>`;
}

/**
 * 已公布值但发布时间未知时的**参考值**单元格（2026-11-21 Codex 复核）。
 *
 * 归档里确实有值（如 ISM Services 2026-10 = 52.3），只是缺发布时钟。按 C54 它
 * 不参与历史回放，但当前展示可以如实给出，并明确标注"发布时间待核"——不能因为
 * 不知道何时可知，就把已知的数值一起藏掉。
 */
function referenceValueCell(event) {
  if (!hasReferenceValue(event)) return "";
  const value = event.reference_value;
  const unit = event.reference_unit ? ` ${event.reference_unit}` : "";
  return `<span class="mc-ref" data-reference-value="${esc(String(value))}" title="来源已给出该值，但未提供发布时刻；不用于历史回放">实际 ${esc(String(value))}${esc(unit)} · 发布时间待核</span>`;
}

export function timelineHtml(timeline, { failed = false } = {}) {
  // ``failed`` 来自 request 结果。区分很重要：读失败说明"不知道有没有"，
  // 读成功但为空才是"确实没有"。把两者写成同一句会让读者把故障读成真实零结果
  // （ACCEPTANCE §2：无事件必须是实际查询后的真实零结果）。
  if (failed) {
    return `<section class="mc-group mc-timeline" data-mc-group="timeline" data-mc-state="failed"><h3>事件日历</h3><p class="mc-empty">事件日历读取失败，未能确认当前排期；可点上方「重新读取」重试。</p></section>`;
  }
  const events = timeline?.all_events || timeline?.summary_events || [];
  return `<section class="mc-group mc-timeline" data-mc-group="timeline"><h3>事件日历</h3>
    ${events.length ? `<ul>${events.slice(0, 12).map(event => `<li>
      <span class="mc-key">${esc(event.display_title || "宏观事件")}</span>
      <time class="mc-time">${esc(clock(event.event_time))}</time>
      <span class="mc-state" data-event-timing="${esc(event.timing || "")}"${
        event.pending_release ? ' data-pending-release="true"' : ""
      }>${esc(timelineStateLabel(event))}</span>
      ${referenceValueCell(event)}
      <span class="mc-src">${esc(event.publisher)}</span></li>`).join("")}</ul>`
      : '<p class="mc-empty">已读取，当前窗口没有已收录的事件排期。</p>'}</section>`;
}

/**
 * 事件状态标签（2026-11-20）。
 *
 * 三种情况必须分开说，因为用户的下一步动作不同：
 * - ``upcoming``：还没到预定时刻（"即将公布"）；
 * - 时刻已过但**没收到发布值**：不是"还没发布"，是"我们手上没有值"。旧文案统一
 *   写"待发布"，于是 2026-11-13 这类早已过去的事件在 11-20 仍写"待发布"，
 *   等于把本地采集缺口说成来源侧尚未公布（ACCEPTANCE §1：不能把缺数伪装成正常流程）；
 * - 有时刻也有值："已公布"。
 */
/** 该事件是否带有"来源已给值、但发布时间未知"的参考值。 */
function hasReferenceValue(event) {
  const value = event?.reference_value;
  return value !== null && value !== undefined && value !== "";
}

export function timelineStateLabel(event) {
  // 2026-11-21（Codex 复核 T03）：三种状态要能同时被读者分辨，而且都不得退化成
  // "已公布"这种笼统说法：
  //   1. 未来排期                    → 即将公布
  //   2. 已到期、本地无值            → 尚未收到发布值
  //   3. 有实际值但**发布时刻未知**   → 有值·发布时间待核
  // 第 3 种真实存在于生产库：108 行里 45 行有 actual_value_num，而 released_at /
  // available_at 全为空。按 C54，发布时间未知时必须保留空值，不能拿抓取时间倒填；
  // 但这不影响"已有实际值"这个事实可读。
  const timing = String(event?.timing || "");
  const state = String(event?.value_state || "");
  const availableAt = event?.available_at || event?.released_at || null;
  if (timing === "upcoming") return "即将公布";
  if (state === "actual_values") {
    return availableAt ? "已公布" : "有值 · 发布时间待核";
  }
  // 2026-11-21（Codex 复核）：参考值通道。来源已给出实际值、但进不了 values
  // （缺发布时钟），此时**不能**再说"尚未收到发布值"——那与本行同时显示的
  // "实际 52.3" 直接矛盾，读者无法判断到底是没值还是不知何时可知。
  if (hasReferenceValue(event)) return "有值 · 发布时间待核";
  if (event?.pending_release) return "尚未收到发布值";
  if (timing === "realized") return "已公布";
  return "时间未知";
}
