import { api, invalidateCache } from "../core/api.js";
import { mountAutomaticRead } from "../ui/automaticRead.js";
import {
  escapeHtml,
  formatDateTime,
  formatNumber,
  impactChip,
  setRoot,
  revealContentOnce,
} from "../core/dom.js";
import { renderDisclosureToggle, setDisclosureState } from "../ui/disclosure.js";
import { createWorkbenchState } from "../core/workbenchState.js?v=operator-core-1";
import { mountWorkbenchUrlState } from "../core/workbenchUrlState.js";
import { markWorkbenchRelations } from "../ui/semanticMotion.js?v=operator-core-1";

const MONTH_NAMES = ["1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"];
const WEEKDAY_NAMES = ["一", "二", "三", "四", "五", "六", "日"];

function macroDayId(dateLike) {
  const date = new Date(dateLike);
  if (Number.isNaN(date.getTime())) return "macro:day:unknown";
  const month = String(date.getUTCMonth() + 1).padStart(2, "0");
  const day = String(date.getUTCDate()).padStart(2, "0");
  return `macro:day:${date.getUTCFullYear()}-${month}-${day}`;
}

function macroEventId(item) {
  const key = item?.event_id || item?.event_key || item?.title || "event";
  const scheduledAt = item?.scheduled_at || "unscheduled";
  return `macro:event:${encodeURIComponent(String(key))}:${encodeURIComponent(String(scheduledAt))}`;
}

function addMonths(date, count) {
  return new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + count, 1));
}

function monthStart(date) {
  return new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), 1));
}

function dayOnly(dateLike) {
  const date = new Date(dateLike);
  return new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()));
}

function filterCalendarItems(items) {
  const now = new Date();
  const start = addMonths(now, -3);
  const end = addMonths(now, 6);
  return items
    .filter((item) => {
      const scheduled = new Date(item.scheduled_at);
      return scheduled >= start && scheduled <= end;
    })
    .sort((a, b) => new Date(a.scheduled_at) - new Date(b.scheduled_at));
}

function diffDirection(item) {
  const released = String(item.status || "").toLowerCase() === "released";
  const actualMissing = item.actual_value_num === null || item.actual_value_num === undefined;
  if (!released || actualMissing) {
    const reason = macroReleaseState(item) === "missing"
      ? "排期已过，发布结果待更新。"
      : "按官方排期等待发布。";
    return { kind: "", label: "", reason, diff: null };
  }
  const consensusMissing = item.consensus_value_num === null || item.consensus_value_num === undefined;
  if (consensusMissing || item.surprise_num === null || item.surprise_num === undefined) {
    return { kind: "event", label: "预期差待核验", reason: "缺少发布前预期或首发值。", diff: null };
  }
  const actual = Number(item.actual_value_num);
  const consensus = Number(item.consensus_value_num);
  const diff = Number(item.surprise_num);
  if (![actual, consensus, diff].every(Number.isFinite)) {
    return { kind: "event", label: "数据待核验", reason: "发布值与预期需要核验。", diff: null };
  }
  const label = diff > 0 ? "高于预期" : diff < 0 ? "低于预期" : "符合预期";
  return { kind: "event", label, reason: label, diff };
}

function renderMacroValue(value) {
  if (value === null || value === undefined || value === "") {
    return "";
  }
  return formatNumber(value, 2);
}

function macroReleaseState(item) {
  if (String(item.status || "").toLowerCase() === "released") return "released";
  if (item.payload_json?.provenance?.time_precision === "date") {
    const day = item.payload_json.local_date || String(item.scheduled_at || "").slice(0, 10);
    const today = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
    return day >= today ? "scheduled" : "missing";
  }
  return new Date(item.scheduled_at).getTime() > Date.now() ? "scheduled" : "missing";
}

function renderCalendarEvent(item) {
  const released = String(item.status || "").toLowerCase() === "released";
  const dateOnly = item.payload_json?.provenance?.time_precision === "date";
  const date = new Date(item.scheduled_at);
  const time = dateOnly ? '<span>时间待定</span>'
    : `<time datetime="${escapeHtml(date.toISOString())}">${date.toISOString().slice(11, 16)} UTC</time>`;
  const status = released ? "已发布" : macroReleaseState(item) === "scheduled" ? "待发布" : "待更新";
  const values = [
    ["实际", released ? renderMacroValue(item.actual_value_num) : ""],
    ["预期", renderMacroValue(item.consensus_value_num)],
    ["前值", renderMacroValue(item.previous_value_num)],
  ].filter(([, value]) => value !== "");
  const direction = diffDirection(item);
  const title = String(item.title || item.event_key || "宏观事件")
    .replace(/，?时刻待核验/g, "").replace(/（\s*）/g, "");
  return `
    <article class="calendar-event" data-calendar-event-id="${escapeHtml(item.event_id || item.event_key || "event")}" data-release-state="${released ? "released" : "scheduled"}">
      <div class="calendar-event-meta">${time}<span>${status}</span></div>
      <span class="calendar-event-title">${escapeHtml(title)}</span>
      ${values.length ? `<dl class="calendar-event-values">${values.map(([label, value]) =>
        `<div><dt>${label}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>` : ""}
      ${direction.diff === null ? "" : `<span class="calendar-event-surprise">${escapeHtml(direction.label)} ${direction.diff > 0 ? "+" : ""}${escapeHtml(formatNumber(direction.diff, 2))}</span>`}
    </article>
  `;
}

function renderMonthGrid(items, activeMonth) {
  const start = monthStart(activeMonth);
  const end = addMonths(start, 1);
  const monthItems = items.filter((item) => {
    const ts = new Date(item.scheduled_at);
    return ts >= start && ts < end;
  });
  const offset = (start.getUTCDay() + 6) % 7;
  const daysInMonth = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0)).getUTCDate();
  const cells = [];

  for (let i = 0; i < offset; i += 1) {
    cells.push('<div class="calendar-day is-empty"></div>');
  }

  for (let day = 1; day <= daysInMonth; day += 1) {
    const date = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth(), day));
    const dayItems = monthItems.filter((item) => dayOnly(item.scheduled_at).getTime() === date.getTime());
    const dayId = macroDayId(date);
    const relatedIds = dayItems.map(macroEventId);
    if (dayItems.length) {
      inspectionRegistry.set(dayId, {
        id: dayId,
        type: "macro-day",
        title: `${date.getUTCFullYear()} 年 ${date.getUTCMonth() + 1} 月 ${day} 日`,
        current: { label: "事件数量", value: String(dayItems.length) },
        interpretation: "选择当天事件行可查看已发布数据、预期与影响解读。",
        evidence: dayItems.map((item) => ({
          id: `${dayId}:${macroEventId(item)}`,
          label: item.title || item.event_key || "宏观事件",
          value: String(item.status || "scheduled").toLowerCase() === "released" ? "已发布" : "待发布",
          relatedIds: [macroEventId(item)],
        })),
        sources: [],
        updatedAt: null,
        relatedIds,
      });
    }
    cells.push(`
      <div class="calendar-day"${dayItems.length ? ` data-workbench-id="${escapeHtml(dayId)}" data-workbench-selectable tabindex="0" role="button" aria-label="选择 ${date.getUTCMonth() + 1} 月 ${day} 日宏观事件"` : ""}>
        <strong>${day}</strong>
        <div class="calendar-event-list">
          ${dayItems.map(renderCalendarEvent).join("")}
        </div>
      </div>
    `);
  }

  return `
    <div class="calendar-head">
      <button id="calendar-prev-month" class="calendar-month-button" type="button" aria-label="查看上个月" title="上个月">
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m12.5 4.5-5 5.5 5 5.5"/></svg>
        <span>上个月</span>
      </button>
      <strong class="calendar-current-month" aria-live="polite">${activeMonth.getUTCFullYear()} 年 ${MONTH_NAMES[activeMonth.getUTCMonth()]}</strong>
      <button id="calendar-next-month" class="calendar-month-button" type="button" aria-label="查看下个月" title="下个月">
        <span>下个月</span>
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="m7.5 4.5 5 5.5-5 5.5"/></svg>
      </button>
    </div>
    <div class="calendar-month-scroll" role="region" aria-label="宏观月历，可左右滚动查看日期" tabindex="0">
      <div class="calendar-weekdays">${WEEKDAY_NAMES.map((name) => `<span>${name}</span>`).join("")}</div>
      <div class="calendar-grid">${cells.join("")}</div>
    </div>
  `;
}

function macroScheduleDisplay(item) {
  const provenance = item.payload_json?.provenance || {};
  if (provenance.time_precision === "date") {
    const day = item.payload_json?.local_date || String(item.scheduled_at || "").slice(0, 10);
    return `${escapeHtml(day)}<small>仅有日期，未收录发布时间</small>`;
  }
  const date = new Date(item.scheduled_at);
  return Number.isFinite(date.getTime()) ? `${date.toISOString().slice(0, 10)}<small>${date.toISOString().slice(11, 16)} UTC</small>` : "时间未收录";
}

function macroSourceLink(item) {
  const scheduleSource = item.payload_json?.provenance?.schedule_source;
  const source = scheduleSource || item.source_ref;
  try {
    const url = new URL(source);
    // Match the backend's verified official schedule hosts. A general
    // release/article source is not itself an official schedule link.
    if (url.protocol !== "https:" || !["bls.gov", "www.bls.gov", "www.federalreserve.gov"].includes(url.hostname)) return "";
    if (!scheduleSource && !url.pathname.startsWith("/schedule/") && !url.pathname.includes("fomccalendar")) return "";
    return `<small><a href="${escapeHtml(url.href)}" target="_blank" rel="noopener noreferrer">官方排期</a></small>`;
  } catch { return ""; }
}

function renderCalendarTable(items) {
  return `
    <div class="table-wrap">
        <table aria-label="宏观事件明细">
          <thead>
            <tr>
              <th>事件</th>
              <th>发布时间（UTC）</th>
              <th>实际</th>
              <th>预期</th>
              <th>前值</th>
              <th>差值</th>
              <th>状态</th>
            </tr>
          </thead>
          ${items.length ? `<tbody>
            ${items.map((item) => {
              const direction = diffDirection(item);
              const isReleased = String(item.status || "").toLowerCase() === "released";
              const actualDisplay = isReleased ? renderMacroValue(item.actual_value_num) : "";
              const consensusDisplay = renderMacroValue(item.consensus_value_num);
              const previousDisplay = renderMacroValue(item.previous_value_num);
              const diffDisplay = direction.diff === null ? "" : `${direction.diff > 0 ? "+" : ""}${formatNumber(direction.diff, 2)}`;
              const releaseState = macroReleaseState(item);
              const stateLabel = isReleased ? "已核验发布值" : releaseState === "missing" ? "尚未收录发布值" : "等待发布";
              const statusDisplay = impactChip("neutral", direction.reason, direction.label || stateLabel);
              const id = macroEventId(item);
              const dayId = macroDayId(item.scheduled_at);
              const inspection = {
                id,
                type: "macro-event",
                title: item.title || item.event_key || "宏观事件",
                current: direction.kind
                  ? { label: "预期差", value: direction.label, marketTone: "neutral" }
                  : { label: "状态", value: stateLabel },
                interpretation: direction.reason || "等待事件发布后解读。",
                evidence: isReleased ? [
                  { id: `${id}:actual`, label: "实际值", value: actualDisplay || "—" },
                  { id: `${id}:consensus`, label: "预期值", value: consensusDisplay || "—" },
                ] : [],
                sources: [],
                updatedAt: null,
                relatedIds: [dayId],
              };
              inspectionRegistry.set(id, inspection);
              return `
                <tr data-macro-release-state="${releaseState}" data-workbench-id="${escapeHtml(id)}" data-workbench-selectable tabindex="0" role="button"
                    data-workbench-title="${escapeHtml(item.title || "")}"
                    data-workbench-value="${escapeHtml(direction.label || stateLabel)}"
                    data-workbench-tone="${escapeHtml(direction.kind || "")}"
                    data-workbench-interpretation="${escapeHtml(direction.reason || "")}"
                    data-workbench-actual="${escapeHtml(actualDisplay)}"
                    data-workbench-consensus="${escapeHtml(consensusDisplay)}"
                    aria-label="${escapeHtml(`查看 ${item.title || "宏观事件"} 上下文`)}">
                  <td>
                    <strong>${escapeHtml(String(item.title || "").replace(/，?时刻待核验/g, "").replace(/（\s*）/g, ""))}</strong>
                    ${macroSourceLink(item)}
                  </td>
                  <td>${macroScheduleDisplay(item)}</td>
                  <td>${actualDisplay}</td>
                  <td>${consensusDisplay}</td>
                  <td>${previousDisplay}</td>
                  <td>${diffDisplay ? `<span class="macro-diff macro-diff-${direction.kind}">${diffDisplay}</span>` : ""}</td>
                  <td>${statusDisplay}</td>
                </tr>
              `;
            }).join("")}
          </tbody><tbody class="macro-filter-empty" hidden><tr><td colspan="7">当前读取范围暂无待发布事件。</td></tr></tbody>` : `<tbody class="macro-table-empty">
            <tr>
              <td colspan="7">
                <div class="macro-empty-state">
                  <strong>当前没有可展示的宏观事件</strong>
                  <span>当前范围暂无事件。系统会自动读取后续发布的排期。</span>

                </div>
              </td>
            </tr>
          </tbody>`}
        </table>
      </div>
  `;
}


// 2026-09-04 (ui-audit P2#13): 空表明细需要真实同步时间,区分
// 「尚未同步」与「同步成功但无事件」。
let workbenchState = null;
let workbenchUrl = null;
let workbenchUnsubscribe = null;
let workbenchInteractionController = null;
const inspectionRegistry = new Map();

function captureMacroFocus(container) {
  const active = document.activeElement;
  if (!active || !container.contains(active)) return null;
  const owner = active.closest("[data-workbench-id]");
  const rows = [...container.querySelectorAll("tr[data-workbench-selectable]")].filter((row) => !row.hidden);
  return {
    id: active.id || null,
    objectId: owner?.dataset.workbenchId || null,
    sourceHref: active.matches("a[href]") ? active.getAttribute("href") : null,
    filter: active.dataset.macroRecords || null,
    rowIndex: rows.indexOf(owner),
  };
}

function restoreMacroFocus(container, context, recordFilter) {
  if (!context) return;
  const visible = (element) => element?.isConnected && !element.closest("[hidden]") && !element.disabled;
  let target = context.id && container.querySelector(`[id="${CSS.escape(context.id)}"]`);
  if (!target && context.filter) target = container.querySelector(`[data-macro-records="${CSS.escape(context.filter)}"]`);
  if (!target && context.objectId) {
    target = container.querySelector(`[data-workbench-id="${CSS.escape(context.objectId)}"]`);
    if (context.sourceHref && target) {
      target = [...target.querySelectorAll("a[href]")].find((link) => link.getAttribute("href") === context.sourceHref) || target;
    }
  }
  // A published/removed event can leave the pending list. Continue from the
  // nearest remaining row, without changing the user's chosen record filter.
  if (!visible(target) && context.rowIndex >= 0) {
    const rows = [...container.querySelectorAll("tr[data-workbench-selectable]")].filter(visible);
    target = rows[Math.min(context.rowIndex, rows.length - 1)];
  }
  if (!visible(target)) target = container.querySelector(`[data-macro-records="${CSS.escape(recordFilter)}"]`);
  if (visible(target)) target.focus({ preventScroll: true });
}

function ensureMacroWorkbench(root, revealSelection = () => {}) {
  if (!workbenchState) workbenchState = createWorkbenchState({ scopeId: "macro-calendar" });
  workbenchInteractionController?.abort();
  workbenchInteractionController = new AbortController();
  const signal = workbenchInteractionController.signal;
  // Official source links own their native click/Enter action. Row selection
  // must not prevent keyboard navigation to those links.
  const selectable = (target) => target instanceof Element && !target.closest("a[href]")
    ? target.closest("[data-workbench-selectable]") : null;
  root.addEventListener("pointerover", (event) => {
    const element = selectable(event.target);
    const id = element?.dataset.workbenchId;
    const item = id && inspectionRegistry.get(id);
    if (item) workbenchState.preview(item);
  }, { signal });
  root.addEventListener("pointerout", (event) => {
    const element = selectable(event.target);
    if (element && !element.contains(event.relatedTarget)) workbenchState.clearPreview();
  }, { signal });
  root.addEventListener("focusin", (event) => {
    const element = selectable(event.target);
    const id = element?.dataset.workbenchId;
    const item = id && inspectionRegistry.get(id);
    if (item) workbenchState.preview(item);
  }, { signal });
  root.addEventListener("focusout", (event) => {
    const element = selectable(event.target);
    if (element && !element.contains(event.relatedTarget)) workbenchState.clearPreview();
  }, { signal });
  root.addEventListener("click", (event) => {
    const element = selectable(event.target);
    if (!element) return;
    const id = element.dataset.workbenchId;
    const item = id && inspectionRegistry.get(id);
    if (item) workbenchState.select(item, { trigger: element });
  }, { signal });
  root.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { workbenchState.clearSelection(); return; }
    if (event.key !== "Enter" && event.key !== " ") return;
    const element = selectable(event.target);
    if (!element) return;
    event.preventDefault();
    const id = element.dataset.workbenchId;
    const item = id && inspectionRegistry.get(id);
    if (item) workbenchState.select(item, { trigger: element });
  }, { signal });
  workbenchUnsubscribe?.();
  let lastSelectionId = workbenchState.getSnapshot().selection?.id || null;
  workbenchUnsubscribe = workbenchState.subscribe((snapshot) => {
    const id = snapshot.selection?.id || null;
    if (id !== lastSelectionId) revealSelection(id);
    lastSelectionId = id;
    markWorkbenchRelations(root, snapshot);
  });
}


// 2026-08-19: market-events-style context bar — unified 3-column card with
// title + inline metrics + actions, replacing the separate summary cards
// and table toolbar. Mirrors the events-context-bar design language.
function renderContextBar(items, isCalendarCollapsed, recordFilter = "scheduled") {
  const scheduled = items.filter((item) => macroReleaseState(item) === "scheduled").length;
  return `
    <div class="macro-calendar-head">
      <div class="macro-record-filters" role="group" aria-label="排期范围">
        <button type="button" class="secondary" data-macro-records="scheduled" aria-pressed="${recordFilter === "scheduled"}">待发布 <small>${scheduled}</small></button>
        <button type="button" class="secondary" data-macro-records="all" aria-pressed="${recordFilter === "all"}">全部记录 <small>${items.length}</small></button>
      </div>
      <div class="macro-context-actions">
        ${renderDisclosureToggle({
          id: "macro-calendar-toggle",
          controls: "macro-calendar-body",
          expanded: !isCalendarCollapsed,
          expandLabel: "展开日历",
          collapseLabel: "收起日历",
          className: "macro-calendar-toggle",
        })}
      </div>
    </div>
  `;
}

// 骨架占位：与真实结构一致，避免"空白 → 加载中 → 内容"三段跳
function renderCalendarSkeleton() {
  return `
    <section id="macro-calendar-container">
      <article class="card macro-calendar-card is-collapsed">
        <header class="macro-calendar-card-head">
          <div class="macro-calendar-head">
            <div class="macro-record-filters" role="group" aria-label="排期范围"><button type="button" class="secondary" disabled>待发布</button><button type="button" class="secondary" disabled>全部记录</button></div>
            <div class="macro-context-actions">
              ${renderDisclosureToggle({
                controls: "macro-calendar-body",
                expanded: false,
                expandLabel: "展开日历",
                collapseLabel: "收起日历",
                className: "macro-calendar-toggle",
                disabled: true,
              })}
            </div>
          </div>
        </header>
        <div id="macro-calendar-body" class="macro-calendar-body" hidden></div>
      </article>
      <div class="workbench-page-layout macro-workbench-layout">
        <article id="macro-calendar-detail" class="card macro-calendar-detail-card">
          <div class="skeleton-cell" style="height:200px"></div>
        </article>
      </div>
    </section>
  `;
}

// 宏观日历卡片：标题行 + 日历网格（标题行在卡片顶部，始终可见）
function renderMacroCalendarCard(items, currentMonth, isCalendarCollapsed, recordFilter) {
  return `
    <article class="card macro-calendar-card${isCalendarCollapsed ? " is-collapsed" : ""}">
      <header class="macro-calendar-card-head">
        ${renderContextBar(items, isCalendarCollapsed, recordFilter)}
      </header>
      <div id="macro-calendar-body" class="macro-calendar-body" ${isCalendarCollapsed ? "hidden" : ""}>
        ${renderMonthGrid(items, currentMonth)}
      </div>
    </article>
  `;
}

// 底栏：context bar 移至页面底部（状态栏上方）
function renderMacroBottomBar(items, isCalendarCollapsed) {
  return `
    <footer class="macro-bottom-bar">
      ${renderContextBar(items, isCalendarCollapsed)}
    </footer>
  `;
}

// 宏观事件明细卡片
function renderMacroDetailCard(items) {
  return `
    <article id="macro-calendar-detail" class="card macro-calendar-detail-card">
      ${renderCalendarTable(items)}
    </article>
  `;
}

export async function renderMacroCalendar({ commands } = {}) {
  if (!workbenchState) workbenchState = createWorkbenchState({ scopeId: "macro-calendar" });
  workbenchUrl = mountWorkbenchUrlState(workbenchState, inspectionRegistry, { fallbackId: "macro-calendar-toggle" });
  let currentMonth = monthStart(new Date());
  let isCalendarCollapsed = true;
  let recordFilter = new URL(location.href).searchParams.has("inspect") ? "all" : "scheduled";
  let disposed = false;
  const pageController = new AbortController();
  let loadRevision = 0, lastRenderSignature = null, lastRenderedMonth = null;
  let expandCalendar = () => {};
  commands?.register({ id: "macro:expand", label: "展开宏观日历", run: () => expandCalendar(true) });
  commands?.register({ id: "macro:close-inspector", label: "取消事件选中", enabled: () => Boolean(workbenchState?.getSnapshot().selection), run: () => workbenchState.clearSelection() });
  let weekdaysScrollHandler = null;
  let fadeRaf = null;
  setRoot(renderCalendarSkeleton());

  const renderStatus = (message, tone = "neutral") => {
    // Status bar removed — macro calendar page no longer shows a persistent status/banner.
    // Call sites are kept as no-ops so loading/error paths need no individual edits.
  };

  async function load(force = false, signal = pageController.signal) {
    const revision = ++loadRevision;
    if (force) invalidateCache("/macro/calendar");
    if (force) renderStatus("正在同步宏观日历", "loading");
    let payload, readError = false;
    try { payload = await api.getMacroCalendar(300, { signal }); }
    catch (error) {
      if (signal.aborted || disposed) return;
      const container = document.getElementById("macro-calendar-container");
      container?.querySelector(".macro-read-status")?.remove();
      container?.insertAdjacentHTML("afterbegin", '<p class="macro-read-status" role="status">日历暂不可读，系统将自动重读。</p>');
      if (lastRenderSignature !== null) return false;
      payload = []; readError = true;
    }
    let items = filterCalendarItems(payload || []);

    if (disposed || signal.aborted || revision !== loadRevision) return;

    const signature = JSON.stringify([items, items.map(macroReleaseState), currentMonth.toISOString()]);
    if (!readError) document.querySelector(".macro-read-status")?.remove();
    if (signature === lastRenderSignature) return !readError;
    if (!readError) lastRenderSignature = signature;
    const container = document.getElementById("macro-calendar-container");
    const focusContext = captureMacroFocus(container);
    const monthKey = currentMonth.toISOString();
    const scrollLeft = lastRenderedMonth === monthKey ? container.querySelector(".calendar-month-scroll")?.scrollLeft || 0 : 0;
    lastRenderedMonth = monthKey;
    const selectedId = workbenchState?.getSnapshot().selection?.id || null;
    workbenchUnsubscribe?.();
    workbenchUnsubscribe = null;
    workbenchState.clearPreview();
    inspectionRegistry.clear();
    // Keep date/row relations without duplicating their values in a sidebar.
    container.innerHTML = `
      ${renderMacroCalendarCard(items, currentMonth, isCalendarCollapsed, recordFilter)}
      <div class="workbench-page-layout macro-workbench-layout">
        ${renderMacroDetailCard(items)}
      </div>
    `;
    const applyRecordFilter = (next) => {
      recordFilter = next;
      let visible = 0;
      container.querySelectorAll("tr[data-macro-release-state]").forEach((row) => {
        row.hidden = next !== "all" && row.dataset.macroReleaseState !== "scheduled";
        if (!row.hidden) visible += 1;
      });
      container.querySelectorAll("[data-macro-records]").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.macroRecords === next)));
      const empty = container.querySelector(".macro-filter-empty");
      if (empty) empty.hidden = visible > 0;
    };
    applyRecordFilter(recordFilter);
    container.querySelectorAll("[data-macro-records]").forEach((button) => button.addEventListener("click", () => {
      workbenchState.clearSelection({ restoreFocus: false });
      applyRecordFilter(button.dataset.macroRecords);
    }));
    revealContentOnce(container, { signal: pageController.signal });
    renderStatus(items.length ? "数据已就绪" : "当前范围暂无宏观事件", items.length ? "success" : "info");
    if (selectedId) {
      const updated = inspectionRegistry.get(selectedId);
      const target = container.querySelector(`[data-workbench-id="${CSS.escape(selectedId)}"]`);
      if (updated && !target?.hidden) workbenchState.select(updated, { trigger: target });
      else workbenchState.clearSelection({ restoreFocus: false });
    }
    ensureMacroWorkbench(document, (id) => {
      const row = id && container.querySelector(`tr[data-workbench-id="${CSS.escape(id)}"]`);
      if (row?.hidden) applyRecordFilter("all");
    });
    workbenchUrl?.dataReady();
    const monthScroll = container.querySelector(".calendar-month-scroll");
    if (monthScroll) monthScroll.scrollLeft = scrollLeft;
    restoreMacroFocus(container, focusContext, recordFilter);
    if (weekdaysScrollHandler) {
      window.removeEventListener("scroll", weekdaysScrollHandler);
      weekdaysScrollHandler = null;
    }

    // Bind the weekday fade only while the calendar is visible. Measuring a
    // hidden row yields a zero rect and would otherwise leave it transparent
    // on the first expansion.
    const bindWeekdaysFade = () => {
      const weekdaysRow = document.querySelector(".macro-calendar-card .calendar-weekdays");
      if (!weekdaysRow || weekdaysScrollHandler) return;
      const FADE_DISTANCE = 40;
      const updateFade = () => {
        if (fadeRaf) return;
        fadeRaf = requestAnimationFrame(() => {
          fadeRaf = null;
          const card = weekdaysRow.closest(".macro-calendar-card");
          if (!card || disposed || !weekdaysRow.isConnected) return;
          const cardRect = card.getBoundingClientRect();
          const rowRect = weekdaysRow.getBoundingClientRect();
          // 当星期横栏上沿距卡片顶边（即表头边缘）< FADE_DISTANCE 时渐隐
          const distFromTop = rowRect.top - cardRect.top;
          const opacity = Math.max(0, Math.min(1, distFromTop / FADE_DISTANCE));
          weekdaysRow.style.opacity = String(opacity);
        });
      };
      weekdaysScrollHandler = updateFade;
      window.addEventListener("scroll", weekdaysScrollHandler, { passive: true });
      updateFade();
    };

    if (!isCalendarCollapsed) bindWeekdaysFade();

    expandCalendar = (expanded) => {
      isCalendarCollapsed = !expanded;
      const card = document.querySelector(".macro-calendar-card");
      const body = document.getElementById("macro-calendar-body");
      const button = document.getElementById("macro-calendar-toggle");
      card?.classList.toggle("is-collapsed", isCalendarCollapsed);
      if (body) body.hidden = isCalendarCollapsed;
      setDisclosureState(button, !isCalendarCollapsed);
      if (isCalendarCollapsed && weekdaysScrollHandler) {
        window.removeEventListener("scroll", weekdaysScrollHandler);
        weekdaysScrollHandler = null;
      } else if (!isCalendarCollapsed) {
        bindWeekdaysFade();
      }
    };
    if (readError) container.insertAdjacentHTML("afterbegin", '<p class="macro-read-status" role="status">日历暂不可读，系统将自动重读。</p>');
    document.getElementById("macro-calendar-toggle")?.addEventListener("click", () => expandCalendar(isCalendarCollapsed));

    document.getElementById("calendar-prev-month").addEventListener("click", async () => {
      workbenchUrl?.clearContext();
      currentMonth = addMonths(currentMonth, -1);
      await load();
    });
    document.getElementById("calendar-next-month").addEventListener("click", async () => {
      workbenchUrl?.clearContext();
      currentMonth = addMonths(currentMonth, 1);
      await load();
    });
    return !readError;
  }

  const loadPromise = load().catch((error) => {
    if (!disposed) workbenchUrl?.dataReady();
    if (!disposed) console.error("macro-calendar:initial-load:error", error);
  });
  const automatic = mountAutomaticRead(({signal}) => load(true, signal), {signal: pageController.signal});
  return {
    async unmount() {
      disposed = true;
      pageController.abort();
      if (fadeRaf) cancelAnimationFrame(fadeRaf);
      if (weekdaysScrollHandler) {
        window.removeEventListener("scroll", weekdaysScrollHandler);
        weekdaysScrollHandler = null;
      }
      void loadPromise.catch(() => null);
      workbenchUnsubscribe?.();
      workbenchUnsubscribe = null;
      workbenchInteractionController?.abort();
      workbenchInteractionController = null;
      workbenchUrl?.destroy();
      workbenchUrl = null;
      workbenchState?.destroy();
      workbenchState = null;
      inspectionRegistry.clear();
    },
    async pause() { automatic.pause(); },
    async resume() { automatic.resume(); },
  };
}
