/** Show only the comparison anchored to this record. Never compare client-side prices. */
import { escapeHtml as esc } from "../../core/dom.js";
import {
  CONDITION_LABELS, JUDGMENT_DIRECTION_LABELS, formatMoment,
  judgmentSetupLabel, judgmentStateLabel, judgmentVersionLabel,
} from "./judgments.js";

const labels = {
  direction:"方向", setup:"形态", state:"发布时状态", expires_at:"到期时间",
  expiry_bars:"期限（K 线根数）", expiry_rule:"期限口径", targets:"目标序列",
  trigger:"触发条件", invalidation:"失效条件",
};
const statusLabels = { changed:"变化", same:"相同", unknown:"无法比较" };

function fieldLabel(key) {
  const [group, name] = key.split(".", 2);
  if (!name) return labels[group] || group;
  return (group === "invalidation" ? "失效 · " : "触发 · ") + (CONDITION_LABELS[name] || name);
}

function display(field, value) {
  if (value == null) return "未知";
  if (field === "targets") return value.length ? value.join("、") : "未设置目标";
  if (field === "expires_at") return formatMoment(value);
  if (field === "expiry_rule") {
    if (value === "explicit_expires_at") return "指定到期时间";
    if (value.endsWith(":observe_bars")) return judgmentVersionLabel(value.split(":")[0]) + " · 观察根数";
  }
  if (field === "direction") return JUDGMENT_DIRECTION_LABELS[value] || value;
  if (field === "state") return judgmentStateLabel(value);
  if (field === "setup") return judgmentSetupLabel(value);
  return value;
}

function renderField({field, before, after, status, price_delta: delta}) {
  const change = status === "changed" && delta ? (delta.startsWith("-") ? delta : "+" + delta) :
    statusLabels[status] || "无法比较";
  return `<tr data-condition-status="${esc(status)}">
    <th scope="row">${esc(fieldLabel(field))}</th>
    <td>${esc(display(field, before))}</td><td>${esc(display(field, after))}</td>
    <td>${esc(change)}</td></tr>`;
}

export function renderConditionChanges(record, comparison) {
  if (!comparison || comparison.status === "initial") return "";
  const note = text => `<p class="tws-caption" data-ws-comparison-note>${text}</p>`;
  if (comparison.status === "unlinked") return note("未登记前版，无法对照条件。");
  if (comparison.status === "different_episode") return note("前后两版的机会阶段不同，未对照条件。");
  if (comparison.status !== "ready" || comparison.judgment_id !== record.judgmentId ||
      !record.priorJudgmentId || comparison.prior_judgment_id !== record.priorJudgmentId ||
      !Array.isArray(comparison.fields) || !comparison.fields.length) {
    return note("前版关联未能核实，暂时只显示所选版本。");
  }
  const changed = comparison.fields.filter(f => f.status === "changed");
  const unknown = comparison.fields.filter(f => f.status === "unknown");
  const same = comparison.fields.filter(f => f.status === "same");
  const summary = [`${changed.length} 项变化`, unknown.length && `${unknown.length} 项无法比较`,
    same.length && `${same.length} 项相同`].filter(Boolean).join(" · ");
  return `<details class="tws-comparison" data-ws-comparison ${changed.length ? "open" : ""}>
    <summary class="tws-evidence-fold__summary">与前版对照 · ${summary}</summary>
    <p class="tws-caption">前版发布于 ${esc(formatMoment(comparison.prior_published_at))}。价差按本版减前版计算，追踪结果各自保留。</p>
    <table aria-label="前版与本版的冻结条件">
      <thead><tr><th scope="col">项目</th><th scope="col">前版</th>
        <th scope="col">本版</th><th scope="col">变化或价差</th></tr></thead>
      <tbody>${[...changed, ...unknown, ...same].map(renderField).join("")}</tbody>
    </table>
  </details>`;
}
