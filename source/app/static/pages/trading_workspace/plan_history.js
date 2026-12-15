/** Research history is scoped to the instrument even when no setup survives. */
import { escapeHtml as esc } from "../../core/dom.js";
import { formatUtc, renderJudgmentReady, renderSavedPlan } from "./view.js?v=workspace-gate-20261213";
import { planStatusLabel } from "./plan_controls.js";

const PAGE_SIZE = 10;
const button = (action, label, disabled = false) =>
  `<button type="button" class="tws-btn" data-history-action="${action}" ${disabled ? "disabled" : ""}>${label}</button>`;

function belongs(row, scope) {
  return row && row.instrument_id === scope.instrument_id && row.market === scope.market &&
    row.horizon === scope.horizon;
}

function reserveEntry(plan) {
  const entries = plan?.budget_entries;
  if (!Array.isArray(entries) || entries.length !== 1) return null;
  const [entry] = entries;
  return entry?.kind === "reserve" && entry.entry_id && entry.risk_amount && entry.margin_amount
    ? entry : null;
}

function releaseVerified(plan, after) {
  const prior = reserveEntry(plan);
  if (!prior || after?.status !== "released" || !Array.isArray(after.budget_entries)) return false;
  const [held, returned] = after.budget_entries;
  return after.budget_entries.length === 2 && held?.kind === "reserve" &&
    held.entry_id === prior.entry_id && returned?.kind === "release" &&
    [held, returned].every(entry => entry.risk_amount === prior.risk_amount &&
      entry.margin_amount === prior.margin_amount);
}

function budgetFacts(plan) {
  if (!plan.budget_entries?.length) return plan.status === "draft" ? "" :
    '<p role="status">原始预留记录不可核实，不能用计划金额代替。</p>';
  return `<h3>研究预算记录</h3>${plan.budget_entries.map(entry => `<p>
    ${entry.kind === "reserve" ? "预留" : entry.kind === "release" ? "释放" : "未知操作"}
    · 风险额 ${esc(entry.risk_amount)} · 保证金 ${esc(entry.margin_amount)}
    <span class="tws-caption">${esc(formatUtc(entry.occurred_at) || "未记录时间")}</span></p>`).join("")}`;
}

function samePlan(row, plan) {
  return belongs(row, plan) && row.plan_id === plan.plan_id && row.snapshot_id === plan.snapshot_id &&
    row.opportunity_id === plan.opportunity_id && (!plan.episode_id || row.episode_id === plan.episode_id);
}

// A reused opportunity id can span different conditions. A newer lifecycle,
// tracking cursor or event from the same opportunity is not a substitute.
export function matchesReview(data, plan) {
  const row = data?.judgments?.[0];
  if (!row?.judgment_id || data.judgments.length !== 1) return false;
  const matches = item => item.instrument_id === plan.instrument_id &&
    item.horizon === plan.horizon && item.opportunity_id === plan.opportunity_id;
  return (!plan.judgment_id || row.judgment_id === plan.judgment_id) &&
    matches(data) && matches(row) && row.snapshot_id === plan.snapshot_id &&
    !(row.episode_id && plan.episode_id && row.episode_id !== plan.episode_id) &&
    (!data.lifecycle || data.lifecycle.judgment_id === row.judgment_id) &&
    Object.keys(data.tracked?.tracking || {}).every(id => id === row.judgment_id) &&
    (data.tracked?.events || []).every(event => event.judgment_id === row.judgment_id);
}

export function createPlanHistory({ plansUrl, reviewUrl, read, release, onReleased, canAct }) {
  let panel, scope, controller, selection;
  let opened = false, reserved = false, offset = 0, busy = false, writing = false;
  let page = null, detail = null, review = null, message = "", confirming = false;

  function cancel() {
    controller?.abort();
    controller = null;
    busy = writing = confirming = false;
  }

  function display() {
    if (!panel || !opened) return;
    const rows = page?.plans || [];
    const index = detail ? rows.findIndex(p => p.plan_id === detail.plan_id) : -1;
    const list = rows.map((p, i) => `
      <button type="button" class="tws-list-item${index === i ? " is-active" : ""}"
        aria-pressed="${index === i}" data-history-row="${i}" ${writing ? "disabled" : ""}>
        <span>${esc(formatUtc(p.created_at) || "未记录时间")} · ${esc(planStatusLabel(p.status))}</span>
        <span class="tws-caption">${esc(p.plan_id)} · ${esc(p.amount ?? "金额未知")}</span>
      </button>`).join("");
    const actions = detail ? `<div class="tws-plan-actions">
      ${button("review", "复盘原判断", busy || !detail.snapshot_id || !detail.opportunity_id)}
      ${detail.status !== "reserved" || !reserveEntry(detail) ? "" : confirming
        ? button("confirm", "确认释放研究预留", busy) + button("cancel", "取消", busy)
        : button("release", "释放预留", busy || !detail.snapshot_id || !detail.opportunity_id)}
      </div>` : "";
    panel.querySelector("[data-history-body]").innerHTML = `
      <div class="tws-plan-actions">
        ${button("filter", reserved ? "查看全部计划" : "只看未释放预留", writing)}
        ${button("refresh", "重新读取", writing)}
        <span class="tws-caption">当前标的与级别 · 包含已退出机会的计划 · 仅限研究预算</span>
      </div>
      <p role="status">${esc(message)}</p>
      <div class="tws-history-grid">
        <div class="tws-history-list">
          ${list || (page ? reserved ? "没有未释放的预留。" : "尚无已保存计划。" : "")}
          ${page && (offset || page.total > PAGE_SIZE) ? `<div class="tws-plan-actions">
            ${button("prev","上一页", writing || !offset)}
            <span>${offset + 1}–${offset + rows.length} / ${page.total}</span>
            ${button("next","下一页", writing || offset + rows.length >= page.total)}
          </div>` : ""}
        </div>
        <div data-history-detail>${detail ? renderSavedPlan(detail, selection) + budgetFacts(detail) + actions : ""}</div>
      </div>
      ${review ? `<section class="tws-judgment" data-history-review>
        <h3>保存时的判断与后续追踪</h3>${renderJudgmentReady({payload:review}, true)}
      </section>` : ""}`;
  }

  async function run(action, rowIndex) {
    if (writing || !opened) return;
    if (action === "release" || action === "cancel") {
      confirming = action === "release" && detail?.status === "reserved";
      display();
      return;
    }
    const plan = detail;
    const submitting = action === "confirm";
    if (submitting && (!confirming || plan?.status !== "reserved")) return;
    if (submitting && !canAct(scope)) {
      confirming = false;
      message = "当前计划正在更新或页面已切换，请核对后重试。";
      display();
      return;
    }
    cancel();
    const request = new AbortController();
    controller = request;
    const { signal } = request;
    const live = () => !signal.aborted && controller === request;
    busy = true;
    writing = submitting;
    review = null;
    message = submitting ? "正在核实并释放预留…" : "正在读取…";
    display();
    try {
      if (action === "review") {
        const result = await read(reviewUrl(plan), signal);
        if (!live()) return;
        if (result.status === 404) message = "没有与保存快照匹配的留存判断。";
        else if (!result.ok) message = "原判断读取失败，请重试。";
        else if (!matchesReview(result.payload, plan)) message = "返回的判断与计划快照不符，已停止展示。";
        else {
          review = result.payload;
          message = "仅展示这份计划绑定的原判断。";
        }
      } else if (submitting || action === "select") {
        const expected = submitting ? plan : page.plans[rowIndex];
        const url = plansUrl + "/" + encodeURIComponent(expected.plan_id) + "?include_budget_entries=true";
        const result = await read(url, signal);
        if (!live()) return;
        if (!result.ok || !samePlan(result.payload, expected) || result.payload.status !== expected.status) {
          detail = null;
          message = "计划身份或状态未能核实，请重新读取列表。";
          return;
        }
        if (submitting) {
          const before = reserveEntry(plan), now = reserveEntry(result.payload);
          if (!before || !now || before.entry_id !== now.entry_id ||
              before.risk_amount !== now.risk_amount || before.margin_amount !== now.margin_amount) {
            message = "预留记录发生变化，请重新读取并核对金额。";
            detail = null;
            return;
          }
        }
        detail = result.payload;
        message = "";
        if (!submitting) return;
        if (!canAct(scope)) {
          message = "计划正在更新，本次未提交释放。";
          return;
        }
        const receipt = await release(plan, signal);
        if (!live()) return;
        if (!receipt.ok) {
          message = "未能确认释放结果，请重新读取计划。";
          detail = null;
          return;
        }
        if (receipt.payload?.plan_id && receipt.payload.plan_id !== plan.plan_id) {
          detail = null;
          message = "释放回执的计划编号不符，请重新核对。";
          return;
        }
        const check = await read(url, signal);
        if (!live()) return;
        if (!check.ok || !samePlan(check.payload, plan) || !releaseVerified(plan, check.payload)) {
          detail = null;
          message = "收到释放回执，但未能核对计划状态和退还金额，请重新读取。";
          return;
        }
        detail = check.payload;
        page.plans = page.plans.map(p => p.plan_id === detail.plan_id ? detail : p);
        message = "已核实预留释放。";
        onReleased(detail);
        if (reserved) {
          writing = false;
          return run("after-release");
        }
      } else {
        const filter = action === "filter" ? !reserved : reserved;
        const start = action === "next" ? offset + PAGE_SIZE : action === "prev" ? offset - PAGE_SIZE : 0;
        const params = new URLSearchParams({...scope, limit:PAGE_SIZE, offset:start});
        if (filter) params.set("status","reserved");
        const result = await read(plansUrl + "?" + params, signal);
        if (!live()) return;
        const data = result.payload;
        if (!result.ok || !belongs(data?.scope, scope) || (data.scope.offset ?? 0) !== start ||
            data.scope.opportunity_id || (data.scope.status ?? null) !== (filter ? "reserved" : null) ||
            !Array.isArray(data.plans) || !Number.isSafeInteger(data.total) ||
            !data.plans.every(p => belongs(p,scope) && p.plan_id && (!filter || p.status === "reserved"))) {
          message = page ? "列表未能更新，暂留上次结果。" : "历史计划未能读取，请重试。";
          return;
        }
        page = data;
        reserved = filter;
        offset = start;
        detail = null;
        message = action === "after-release" ? "已核实预留释放。" : "";
      }
    } catch {
      if (live()) message = "读取未完成，请重新核对计划状态。";
    } finally {
      if (live()) {
        busy = writing = false;
        display();
      }
    }
  }

  function reset() {
    cancel();
    opened = reserved = false;
    offset = 0;
    page = detail = review = null;
    message = "";
  }

  function mount(node, selected) {
    const next = { market:selected.market, horizon:selected.horizon, instrument_id:selected.instrument?.instrument_id };
    if (!node || !belongs(scope, next)) reset();
    scope = next;
    panel = node;
    selection = selected;
    if (!node) return;
    node.open = opened;
    display();
    node.addEventListener("toggle", () => {
      if (node !== panel || node.open === opened) return;
      opened = node.open;
      if (opened) void run("refresh");
      else {
        reset();
        node.querySelector("[data-history-body]").replaceChildren();
      }
    });
    node.addEventListener("click", event => {
      const b = event.target.closest("button");
      if (!b || node !== panel) return;
      if (b.dataset.historyAction) void run(b.dataset.historyAction);
      else if (b.hasAttribute("data-history-row")) void run("select", Number(b.dataset.historyRow));
    });
  }
  return { mount, destroy:reset, refresh:() => run("refresh"), isWriting:() => writing };
}
