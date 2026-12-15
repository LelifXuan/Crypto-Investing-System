/** Lazy, read-only history. An opportunity may have several publications. */
import { escapeHtml as esc } from "../../core/dom.js";
import { formatUtc, renderJudgmentReady } from "./view.js?v=workspace-gate-20261213";
import { EVENT_TIMING_LABELS, REVISION_KIND_META, judgmentSetupLabel, judgmentStateLabel } from "./judgments.js";
import { matchesReview } from "./plan_history.js";

const phases = [
  ["", "全部"], ["watching", "观察中"], ["triggered", "触发后追踪中"],
  ["terminal", "已结束"], ["frozen_only", "仅有原判断"], ["unknown", "暂停或未知"],
];
const inScope = (row, scope) => row && row.instrument_id === scope.instrument_id && row.horizon === scope.horizon;

function validPage(page, scope, phase, through, cursor, grouped, structureId) {
  return inScope(page, scope) && (page.phase || "") === phase && (page.through || "") === through &&
    !!page.grouped === grouped && (page.structure_id || "") === structureId &&
    (page.cursor || "") === cursor && ["ready", "tracking_unavailable"].includes(page.availability) &&
    Array.isArray(page.rows) && (!page.next_cursor || page.next_cursor === page.rows.at(-1)?.judgment_id) &&
    page.rows.every(row => inScope(row, scope) && row.judgment_id && row.snapshot_id &&
      (!(grouped || structureId) || (row.structure && /^[a-f0-9]{64}$/.test(row.structure.structure_id) &&
        (!structureId || row.structure.structure_id === structureId))) &&
      row.opportunity_id && (!phase || row.phase === phase) &&
      (!through || row.published_at.slice(0, 10) <= through));
}

const observations = {
  triggered:"已触发", expired:"到期未触发", invalidated:"触发前失效", ambiguous:"路径歧义",
  pending:"等待中", timing_uncertain:"发布前或跨发布", unknown:"无法核对",
};

const priorTracking = {
  ...observations, triggered: "发布后触及入场区", pending: "尚无本版事件",
  expired: "本版到期未触区", invalidated: "本版触区前失效",
};

function breakdown(facts, labels) {
  return Object.keys(labels).filter(key => facts[key])
    .map(key => labels[key] + " " + String(facts[key])).join(" · ");
}

function observationLine(counts) {
  if (!counts.verified_structures || !counts.first_observations) return "";
  if (!counts.prior_tracking) {
    return '<p class="tws-caption" data-archive-observations>旧统计未区分原形态状态，暂不展示触发比例。</p>';
  }
  const facts = counts.first_observations;
  const ratio = counts.resolved
    ? `新触发比例 ${facts.triggered || 0}/${counts.resolved}` : "暂无可判定的触发比例";
  const notes = [
    "每个结构只计最早可核实的一版", breakdown(facts, observations), ratio,
    "仅统计原形态尚未触发、发布后可核实的触发、到期和失效",
  ];
  const prior = facts.previously_triggered
    ? `<p class="tws-caption" data-archive-prior>原形态已触发 ${esc(String(facts.previously_triggered))} · ${esc(breakdown(counts.prior_tracking, priorTracking))} · 后续触价不计入新触发比例</p>` : "";
  if (facts.not_waiting) notes.push(`已结束或状态不明 ${facts.not_waiting}，不计入比例`);
  return `<p class="tws-caption" data-archive-observations>${esc(notes.filter(Boolean).join(" · "))}</p>${prior}`;
}

function countsLine(page) {
  const c = page?.counts;
  if (!c) return "";
  const verified = c.verified_structures ? `核实 ${esc(String(c.verified_structures))} 个结构` :
    c.versions ? "没有可核实的结构" : "没有发布记录";
  const missing = c.without_anchor ? ` · ${esc(String(c.without_anchor))} 版缺少可核验锚点，未计入结构数` : "";
  return `<p class="tws-caption" data-archive-counts>所选日期内全部阶段 · ${esc(String(c.versions))} 版
    （首版 ${esc(String(c.initial))} · 实质修订 ${esc(String(c.substantive))} · 同条件重发 ${esc(String(c.republished))} · 未分类 ${esc(String(c.unclassified))}） · ${verified}${missing}</p>${observationLine(c)}`;
}

function item(row, index, active, grouped) {
  const direction = {long:"多头",short:"空头"}[row.direction] || "方向未登记";
  // The publication state and the later tracker have separate clocks. Only
  // fall back to the original state when no tracking cursor exists.
  const label = row.phase === "frozen_only"
    ? "仅有原判断 · " + (judgmentStateLabel(row.state) || "状态未知")
    : row.label;
  const timing = EVENT_TIMING_LABELS[row.first_event_timing];
  const anchor = row.structure;
  const labelVersion = REVISION_KIND_META[row.revision_kind]?.label || "未分类";
  const version = row.structure_version ? `第 ${row.structure_version} 版 · ${labelVersion}` : labelVersion;
  const observation = anchor?.first_observation === "previously_triggered"
    ? "原形态已触发 · " + (priorTracking[anchor.first_tracking] || "追踪待核实")
    : anchor?.first_observation === "not_waiting" ? "已结束或状态不明，未计入比例"
      : observations[anchor?.first_observation];
  const first = anchor?.first_judgment_id === row.judgment_id;
  const observationNote = observation && (first || grouped)
    ? `<span class="tws-caption">${first ? "本版计入结构统计" : "该结构最早可核实版本"} · ${esc(observation)}</span>` : "";
  const analysis = anchor && row.as_of
    ? `<span class="tws-caption">分析时点 ${esc(formatUtc(row.as_of))}</span>` : "";
  const detail = anchor ? `<span class="tws-caption">${anchor.kind === "support" ? "支撑" : "压力"} ${esc(anchor.price)} · ${esc(formatUtc(anchor.bar_close))}</span>
    <span class="tws-caption">${anchor.kind === "support" ? "支撑" : "压力"}确认于 ${esc(formatUtc(anchor.confirmed_close))} · ${esc(version)}</span>` : "";
  return `<button type="button" class="tws-list-item${active ? " is-active" : ""}"
    data-archive-row="${index}" aria-pressed="${active}">
    <span>${esc(formatUtc(row.published_at))} · ${row.phase !== "frozen_only" ? "本版追踪 · " : ""}${esc(label)}</span>
    ${row.state === "triggered" && row.phase !== "frozen_only" ? '<span class="tws-caption">发布时原形态已触发</span>' : ""}
    ${timing && row.first_event_timing !== "unknown" ? `<span class="tws-caption">${esc(timing)}</span>` : ""}
    <span class="tws-caption">${esc(judgmentSetupLabel(row.setup) || "未登记形态")} · ${esc(direction)}</span>
    ${analysis}${detail}${observationNote}
  </button>${grouped ? `<button type="button" class="tws-btn" data-archive-group="${index}">查看该结构的 ${esc(String(anchor.versions))} 个版本</button>` : ""}`;
}

export function createJudgmentHistory({read, reviewUrl}) {
  let panel, scope, request, page, selected, review;
  let opened = false, message = "", trail = [];

  function reset() {
    request?.abort();
    opened = false;
    page = review = selected = null;
    trail = [];
    message = "";
  }

  function display() {
    if (!panel || !opened) return;
    const phase = page?.phase || "";
    const rows = page?.rows || [];
    const missing = page?.availability === "tracking_unavailable";
    const grouped = !!page?.grouped;
    const member = !!page?.structure_id;
    const controls = phases.map(([value, title]) =>
      `<button type="button" class="tws-btn${phase === value ? " tws-btn--primary" : ""}"
        data-archive-phase="${value}" aria-pressed="${phase === value}">${title}</button>`).join("");
    panel.querySelector("[data-archive-body]").innerHTML = `
      <p class="tws-caption">${grouped ? "同标的、级别、形态和方向下，按支撑或压力的价格、所在 K 线及确认时刻去重。每组显示最新版，阶段筛选以该版为准。" :
        member ? "仅查看同一结构的历次发布。选择任一版可核对当时条件和追踪。" :
        "当前标的和级别的全部发布版本，含未保存计划的判断。阶段按最新追踪记录显示。"}</p>
      ${countsLine(page)}
      <div class="tws-plan-actions">
        <button type="button" class="tws-btn" data-archive-mode>${grouped ? "查看全部版本" : member ? "返回结构汇总" : "按结构去重"}</button>
        ${controls}
        <label>发布截至（UTC） <input class="tws-btn" type="date" data-archive-date value="${esc(page?.through || "")}"></label>
        <button type="button" class="tws-btn" data-archive-refresh>重新读取</button>
      </div>
      <p role="status">${esc(message || (missing ? "追踪结果暂不可读，可查看全部原判断。" : ""))}</p>
      <div class="tws-history-grid">
        <div class="tws-history-list">
          ${rows.map((row, i) => item(row, i, selected === row, grouped)).join("") ||
            (page && page.availability !== "unavailable" && !(missing && phase) ?
              grouped ? "当前筛选下没有可核实的结构，可查看全部版本。" : "当前范围内没有留存判断。" : "")}
          ${trail.length || page?.next_cursor ? `<div class="tws-plan-actions">
            <button type="button" class="tws-btn" data-archive-prev ${trail.length ? "" : "disabled"}>上一页</button>
            <span>第 ${trail.length + 1} 页</span>
            <button type="button" class="tws-btn" data-archive-next ${page.next_cursor ? "" : "disabled"}>下一页</button>
          </div>` : ""}
        </div>
        <div data-archive-review>${review ? `<section class="tws-judgment">
          <h3>${esc(formatUtc(selected.published_at))} 发布的判断与追踪记录</h3>
          ${renderJudgmentReady({payload:review}, true)}</section>` :
          rows.length && !selected ? '<p class="tws-caption">选择一次发布，核对当时条件、后续事件和已收盘行情推演。</p>' : ""}
        </div>
      </div>`;
  }

  async function load({row, phase = page?.phase || "", through = page?.through || "", stack = [],
    grouped = !!page?.grouped, structureId = page?.structure_id || ""} = {}) {
    request?.abort();
    request = new AbortController();
    const {signal} = request;
    const cursor = stack.at(-1) || "";
    const params = new URLSearchParams({...scope, limit:10});
    if (grouped) params.set("grouped", "true");
    if (structureId) params.set("structure_id", structureId);
    if (phase) params.set("phase", phase);
    if (through) params.set("through", through);
    if (cursor) params.set("cursor", cursor);
    selected = row;
    review = null;
    message = row ? "正在核对原判断…" : "正在读取历史判断…";
    display();
    try {
      const url = row ? reviewUrl(row) : "/api/v1/trading-workspace/judgments?" + params;
      const {ok, payload} = await read(url, signal);
      if (signal.aborted) return;
      if (!ok) throw new Error();
      message = "";
      if (row) {
        if (matchesReview(payload, row) && payload.judgments[0].episode_id === row.episode_id) {
          review = payload;
        } else message = "返回的判断与所选版本不符，请重新读取。";
      } else {
        if (!validPage(payload, scope, phase, through, cursor, grouped, structureId) ||
            payload.availability === "unavailable" || ((grouped || structureId) && !payload.counts))
          throw new Error();
        page = payload;
        trail = stack;
      }
    } catch {
      if (signal.aborted) return;
      message = row ? "无法读取此版本，请重新选择。" :
        page ? "历史判断未能更新，暂留上次列表。" : "历史判断暂不可读，请重试。";
    }
    display();
  }

  function mount(node, selection) {
    const next = {instrument_id:selection.instrument?.instrument_id, horizon:selection.horizon};
    if (!node || !inScope(scope, next)) reset();
    panel = node;
    scope = next;
    if (!node) return;
    node.open = opened;
    display();
    node.addEventListener("toggle", () => {
      if (node !== panel || node.open === opened) return;
      opened = node.open;
      if (opened) void load();
      else {
        reset();
        node.querySelector("[data-archive-body]").replaceChildren();
      }
    });
    node.addEventListener("change", event => {
      if (node === panel && opened && event.target.matches("[data-archive-date]"))
        void load({through:event.target.value});
    });
    node.addEventListener("click", event => {
      const b = event.target.closest("button");
      if (!b || node !== panel || !opened) return;
      const d = b.dataset;
      if ("archiveRow" in d) void load({row:page.rows[Number(d.archiveRow)]});
      else if ("archiveMode" in d) void load({grouped:!page?.grouped, structureId:"", phase:""});
      else if ("archiveGroup" in d) void load({
        grouped:false, structureId:page.rows[Number(d.archiveGroup)].structure.structure_id, phase:"",
      });
      else if ("archivePhase" in d) void load({phase:d.archivePhase});
      else if ("archiveNext" in d) void load({stack:[...trail, page.next_cursor]});
      else if ("archivePrev" in d) void load({stack:trail.slice(0, -1)});
      else if ("archiveRefresh" in d) void load();
    });
  }

  return {mount, destroy() { reset(); panel = null; }};
}
