// app/static/pages/strategy/renderScanMatrix.js
import { escapeHtml } from "../../core/dom.js";
import { hasValidExecutionLevels } from "./executionLevels.js";

const TIMEFRAME_LABELS = { "1w": "周线", "1d": "日线", "4h": "4H" };

// The scan is a trade surface. A research bias enters it only after the
// complete execution and risk gate passes. Unpublished data stays pending;
// stale last-known-good remains in storage but is not a current opportunity.
const DATA_PENDING_STATES = ["missing", "warming", "error", "unknown"];
const DATA_STALE_STATES = ["stale", "stale_revalidating"];
const DATA_PENDING_LABEL = "数据准备中";
const DATA_STALE_LABEL = "数据更新中";
const DATA_PENDING_HINT = {
  missing: "该周期分析尚未生成",
  warming: "首次分析中",
  error: "分析暂不可读，系统将自动重读",
  stale: "已过期，更新中",
  unknown: "数据状态待确认",
};
const DATA_PENDING_TOOLTIP = "该周期数据未就绪";

// Gate reasons are internal codes; the cell tooltip shows them in the user's
// words so a rejected cell never reads as an unexplained dash.
const GATE_REASON_LABELS = {
  data_not_fresh: "数据未就绪",
  strategy_degraded: "推演链路降级",
  no_direction: "多周期无方向",
  unified_direction_not_aligned: "跨周期执行方向尚未确认",
  timeframe_not_executable: "该周期仅供结构研判",
  trade_permission_not_granted: "当前没有开仓许可",
  confidence_below_gate: "证据质量未达门槛",
  score_below_gate: "综合评分不足",
  risk_reward_below_gate: "盈亏比不足",
  direction_gap_below_gate: "多空分歧不足",
  insufficient_alignment: "多周期未共振",
  direction_conflict: "周期方向冲突",
  position_cap_restricted: "仓位受限",
  explicit_conflict: "存在显式冲突",
  WAIT_DATA: "执行数据准备中",
  WAIT_LEVELS: "进出场价位待确认",
  WAIT_TRIGGER: "等待入场触发",
  WAIT_RISK: "风险预算不足",
  NO_DIRECTION: "该周期暂无方向",
  BLOCKED: "该周期暂停开仓",
  PRICE_UNAVAILABLE: "市场价格尚未就绪",
  period_decision_missing: "该周期决策正在生成",
  invalid_execution_levels: "执行价位几何关系无效",
};

// A3（2026-11-16）：真实 API 里「计划在、价位缺/无效」只剩这两个信号。
// opportunity_scanner 对非合格单元把 direction 归一为 WAIT/「无机会」，
// scan_safety 则把 qualified+价位无效单元撤成 cache_state=missing 并带上
// invalid_execution_levels。两类都必须落 plan 态，而不是 idle/pending。
const PLAN_GAP_REASONS = ["WAIT_LEVELS", "invalid_execution_levels"];

/**
 * Describe one matrix cell in the single shared vocabulary.
 *
 * Kinds:
 *   "pending"   — payload is missing / warming / error: not a market view
 *   "stale"     — payload is stale: no current trading permission
 *   "plan"      — a direction is forming but entry/stop/target prices are
 *                 missing or geometrically invalid: not a trade opportunity
 *   "qualified" — payload is fresh and passed every execution gate
 *   "idle"      — payload is fresh but has no executable opportunity
 *
 * 2026-11-11（用户可用性优化 批次3，视觉复核后修正）：用 `primary`（主文本）
 * 区分「这是结论」与「这是缺数据」。缺陷背景：pending 与 idle 的 direction
 * 都是空串，渲染时都落到同一个 `<strong>—</strong>`，于是「算完了确实没机会」
 * 与「还没算」在视觉上完全一致，而两者对应完全相反的用户行动。
 *
 * 2026-11-16（FIX-1/A3+A5，交易有效性审查 P2）：plan 提升为独立 kind。
 * 缺陷背景：真实 WAIT_LEVELS 单元（有方向缺价位）被 opportunity_scanner
 * 清空方向后按 idle 渲染「无机会」，与同屏结论行「另有 N 格已有方向但
 * 进出场价位待补齐」自相矛盾；plan 与 pending 共用 `scan-cell-pending`
 * 虚线扫光样式，「价位待补」与「数据准备中」视觉不可分。现在 plan 有
 * 自己的 kind / class / 样式，并可由真实 API 信号（qualification_reasons
 * 中的 WAIT_LEVELS / invalid_execution_levels）到达。
 *
 * primary / label 规则（主文本说结论，副文本只补充，不得同义重复）：
 *   idle      → primary "无机会"，无 label       （结论）
 *   pending   → primary ""，label "数据准备中"    （未定论，配虚线 + 扫光）
 *   stale     → primary "上次：做多"（如有），label "数据更新中"
 *   plan      → primary "—"，label "计划待核验"   （唯一保留横杠：价位待补；
 *               实线弱底，不与 pending 的虚线扫光共用视觉）
 *   qualified → primary "做空"/"做多" + 方向图标，无 label
 *
 * @param {object|undefined} item - ScanItem for this instrument + timeframe
 * @returns {{kind: string, label: string, direction: string, directionKey: string,
 *            primary: string, tone: string, clickable: boolean, tooltip: string}}
 */
export function cellState(item) {
  const cacheState = String(item?.cache_state || "").toLowerCase();
  const pendingHint = DATA_PENDING_HINT[cacheState] || DATA_PENDING_HINT.unknown;
  const gateReasons = Array.isArray(item?.qualification_reasons)
    ? item.qualification_reasons
    : [];
  const gateText = gateReasons
    .map((reason) => GATE_REASON_LABELS[reason] || String(reason || ""))
    .filter(Boolean)
    .join(" · ");
  // A3: 「计划在、价位缺/无效」的真实信号（见 PLAN_GAP_REASONS 注释）。
  const planGap = PLAN_GAP_REASONS.some((code) => gateReasons.includes(code));

  const pendingCell = () => ({
    kind: "pending",
    label: item?.refresh_status === "failed" ? "更新失败"
      : item?.refresh_status === "success" ? "数据不足" : DATA_PENDING_LABEL,
    direction: "",
    directionKey: "",
    primary: "",
    tone: "neutral",
    clickable: false,
    tooltip: `${pendingHint}${gateText ? `（${gateText}）` : ""}。${DATA_PENDING_TOOLTIP}`,
  });

  if (!item || !["fresh", ...DATA_STALE_STATES, ...DATA_PENDING_STATES].includes(cacheState)) {
    return pendingCell();
  }

  const direction = String(item.direction || "").toUpperCase();
  const directional = direction === "LONG" || direction === "SHORT";
  const directionLabel = item.direction_label
    || (direction === "LONG" ? "做多" : direction === "SHORT" ? "做空" : "无机会");

  // Show a direction already present in the last published scan as history,
  // never as current permission. No direction is reconstructed when absent.
  if (DATA_STALE_STATES.includes(cacheState)) {
    return {
      kind: "stale",
      label: DATA_STALE_LABEL,
      direction: directional ? `上次：${direction === "LONG" ? "做多" : "做空"}` : "",
      directionKey: "",
      // 无方向时不画横杠：横杠在中文界面读作「缺数据」，会与 idle 混淆。
      primary: directional ? `上次：${direction === "LONG" ? "做多" : "做空"}` : "",
      tone: "neutral",
      clickable: false,
      tooltip: `${pendingHint}${gateText ? `（${gateText}）` : ""}。上次方向已过期，不代表当前交易许可`,
    };
  }

  // A5: plan 是独立 kind + 独立 class（scan-cell-plan，实线弱底），不再与
  // pending 的虚线扫光共用视觉。触发面（A3）：
  //   a) qualified 却价位缺项/几何无效——显示层最后一道防线；
  //   b) 真实 WAIT_LEVELS / scan_safety 撤单（fresh 或 missing 缓存态）。
  // 横杠「—」是唯一保留给「价位待补」的字形。
  const levelsOk = item.qualified === true && hasValidExecutionLevels(item);
  if (!levelsOk
    && (item.qualified === true || (planGap && ["fresh", "missing"].includes(cacheState)))) {
    return {
      kind: "plan", label: "计划待核验", direction: "", directionKey: "",
      primary: "—",
      tone: "neutral",
      clickable: false, tooltip: "入场区间、止损或目标价缺失或关系无效，暂不能视为交易机会。",
    };
  }

  // 数据管线未就绪（missing/warming/error）在 plan 判定之后：只有真实携带
  // 计划缺口信号的 missing 单元才落 plan 态，其余仍按「数据准备中」渲染。
  if (DATA_PENDING_STATES.includes(cacheState)) {
    return pendingCell();
  }

  // A rejected scan cell remains neutral and absent from the ranked trade
  // list, but its published decision can still be inspected in the drawer.
  if (item.qualified !== true || !directional) {
    return {
      kind: "idle",
      // 2026-11-11：算完了确实没机会，是一个**结论**，必须长得像结论而不是缺数据。
      // 结论直接作主文本，不再另加一行「无机会」的副标签（否则两行同义）。
      label: "",
      direction: "",
      directionKey: "",
      primary: "无机会",
      tone: "neutral",
      clickable: true,
      tooltip: gateText
        ? `本周期未形成完整交易计划：${gateText}。点击查看判断依据`
        : "数据已就绪，本周期没有通过完整交易门禁的机会；点击查看判断依据",
    };
  }
  return {
    kind: "qualified",
    label: "",
    direction: directionLabel,
    directionKey: direction,
    primary: directionLabel,
    tone: direction === "LONG" ? "bullish" : "bearish",
    clickable: true,
    tooltip: `${item.summary || "扫描时通过门槛"}。点击详情核验最新价格`,
  };
}

const DIRECTION_ICON_PATH = {
  bullish: "M6 15V5m0 0-4 4m4-4 4 4",
  bearish: "M6 3v10m0 0-4-4m4 4 4-4",
};
const DIRECTION_ICON_BY_KEY = { LONG: DIRECTION_ICON_PATH.bullish, SHORT: DIRECTION_ICON_PATH.bearish };

const RANKED_EMPTY_TOP_REASONS = 3;

/**
 * Aggregate matrix cell states for the ranked empty panel (UI3-STATE-003).
 * Counts only what actually happened per published cell: computed / pending /
 * stale, plus the most frequent gate reasons among computed-but-unqualified
 * cells. Honest accounting — the summary never invents opportunities.
 * @param {Array} matrix - ScanItem[] from /strategy/scan
 * @returns {{total: number, computed: number, pending: number, stale: number,
 *            topReasons: Array<{code: string, label: string, count: number}>}}
 */
export function summarizeMatrixCells(matrix) {
  const cells = Array.isArray(matrix) ? matrix : [];
  let computed = 0;
  let pending = 0;
  let stale = 0;
  const reasonCounts = new Map();
  for (const item of cells) {
    const kind = cellState(item).kind;
    if (kind === "pending") {
      pending += 1;
      continue;
    }
    if (kind === "stale") {
      stale += 1;
      continue;
    }
    computed += 1;
    if (item?.qualified === true) continue;
    const reasons = Array.isArray(item?.qualification_reasons)
      ? item.qualification_reasons
      : [];
    for (const reason of reasons) {
      const code = String(reason || "").trim();
      if (!code) continue;
      reasonCounts.set(code, (reasonCounts.get(code) || 0) + 1);
    }
  }
  const topReasons = [...reasonCounts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, RANKED_EMPTY_TOP_REASONS)
    .map(([code, count]) => ({ code, label: GATE_REASON_LABELS[code] || code, count }));
  // WAIT_LEVELS 可能被 top-N 截掉，但它与「没方向」性质不同（计划缺数字 vs
  // 市场没方向），结论行要单独提，所以单独取计数而不是从 topReasons 里找。
  const waitLevels = reasonCounts.get("WAIT_LEVELS") || 0;
  return { total: cells.length, computed, pending, stale, topReasons, waitLevels };
}

/**
 * 矩阵结论行（2026-11-11 视觉复核新增）。
 *
 * 缺陷背景：15 格全部「无机会」时，整张表是 15 个一模一样的方框，用户读完
 * 得到的信息量为零，且每个方框都带边框和底色、看起来像 15 个可点按钮。
 * 用户真正要的是「到底有没有机会」这一句话。
 *
 * 只在「全部已算完且无一合格」时输出；任何一格 pending/stale 或 qualified
 * 都不输出，避免把「还没算」说成「没有」。
 */
function matrixConclusion(summary) {
  const { total, computed, pending, stale, topReasons, waitLevels = 0 } = summary;
  if (!total || computed !== total || pending || stale) return "";
  if (topReasons.length === 0 && !waitLevels) return "";
  // 原因里既有「未成方向」也有「价位待补」，两者性质不同：
  // 前者是市场没给方向，后者是计划还缺数字。分开表述，不混成一句
  // 「全部未达入场门槛」——那会把待补计划说成已否决。
  const others = topReasons.filter((r) => r.code !== "WAIT_LEVELS");
  const parts = [];
  if (others.length) {
    parts.push(`主要原因：${others.slice(0, 2).map((r) => `${r.label}（${r.count} 格）`).join("、")}`);
  }
  if (waitLevels) {
    parts.push(`另有 ${waitLevels} 格已有方向但进出场价位待补齐`);
  }
  return `<p class="scan-matrix-conclusion" role="status">`
    + `本批 ${total} 格均已计算完成，没有可执行机会。${parts.join("；")}。`
    + `</p>`;
}

/**
 * Render the instrument × timeframe opportunity matrix.
 * @param {Array} matrix - ScanItem[] from /strategy/scan
 * @param {Array} instruments - appState.instruments array
 * @param {Function} onSelect - callback(instrumentId, timeframe) when a cell is clicked
 */
export function renderScanMatrix(matrix, instruments, onSelect) {
  const rows = instruments
    .map((inst) => {
      const cells = ["1w", "1d", "4h"]
        .map((tf) => {
          const item = matrix.find(
            (m) => (
              m.instrument_id === inst.id || m.instrument_code === inst.code
            ) && m.timeframe === tf
          );
          return renderCell(item, inst.id, tf);
        })
        .join("");
      return `<tr>
        <td class="scan-matrix-code">${escapeHtml(inst.code)}</td>
        ${cells}
      </tr>`;
    })
    .join("");

  return `
    <style>
      /* A5（2026-11-16 交易有效性审查 P2）：plan 态（有方向、价位待补/关系
         无效）不得与 pending「数据准备中」共用虚线扫光样式——「计划缺数字」
         与「系统还在算」是两种用户行动。共享 CSS 不在本改动作用域内，规则
         随矩阵局部下发；只用既有 token，不引入新色值。
         plan = 实线 + 弱底（计划在、数字缺）；
         pending = 虚线 + 扫光（数据准备中，见 editorial.css）。 */
      body[data-page="ai-strategy"] .scan-cell-plan .scan-cell-btn {
        border: 1px solid var(--border-light);
        background: var(--surface-elevated);
        box-shadow: none;
        color: var(--text-secondary);
      }
    </style>
    ${matrixConclusion(summarizeMatrixCells(matrix))}
    <div class="table-wrap">
      <table class="scan-matrix-table">
        <thead>
          <tr>
            <th>品种</th>
            <th>${TIMEFRAME_LABELS["1w"]}</th>
            <th>${TIMEFRAME_LABELS["1d"]}</th>
            <th>${TIMEFRAME_LABELS["4h"]}</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    <p class="scan-matrix-hint">执行周期：周线用日线，日线用 4H，4H 用 1H。</p>
  `;
}

function renderCell(item, instrumentId, timeframe) {
  const state = cellState(item);
  const cls = ["scan-cell"];
  if (state.kind === "pending") cls.push("scan-cell-pending");
  if (state.kind === "plan") cls.push("scan-cell-plan");
  if (state.kind === "stale") cls.push("scan-cell-stale");
  if (state.kind === "idle") cls.push("scan-cell-wait");
  const attrs = state.clickable
    ? `data-instrument="${escapeHtml(instrumentId)}" data-timeframe="${escapeHtml(timeframe)}"`
    : 'disabled aria-disabled="true"';
  const iconPath = DIRECTION_ICON_BY_KEY[state.directionKey];
  const directionIcon = iconPath
    ? `<svg class="scan-cell-direction-icon" viewBox="0 0 12 18" aria-hidden="true">
         <path d="${iconPath}" />
       </svg>`
    : "";
  // 2026-11-11（视觉复核修正）：主文本 = 这一格对用户说的那句话，副文本只在
  // 需要补充时出现。此前的写法对 idle 同时输出「无」+「无机会」，两行说同一
  // 件事（pytest 分别断言两个字段都过，但没人看它们叠在一起的样子）。
  //   pending  → 无主文本，副文本「数据准备中」（+ 虚线 + 扫光）
  //   idle     → 主文本「无机会」，无副文本（+ 实线）
  //   stale    → 主文本「上次：做多」（如有），副文本「数据更新中」
  //   plan     → 副文本「计划待核验」，此处「—」表达「价位待补」
  //              （独立 scan-cell-plan：实线弱底，无扫光——A5）
  //   qualified→ 主文本「做空」+ 方向图标
  const strong = state.primary
    ? `<strong${state.primary === "—" ? ' aria-hidden="true"' : ""}>${escapeHtml(state.primary)}${directionIcon}</strong>`
    : "";
  const small = state.label ? `<small>${escapeHtml(state.label)}</small>` : "";
  // data-kind 供门禁断言「不同语义不得共用同一 class」（见
  // tests/test_availability_contract.py::test_scan_cell_kinds_use_distinct_classes）。
  return `<td class="${cls.join(" ")}" data-tone="${escapeHtml(state.tone)}" data-kind="${escapeHtml(state.kind)}">
    <button class="scan-cell-btn" type="button" title="${escapeHtml(state.tooltip)}" ${attrs}>
      ${strong}
      ${small}
    </button>
  </td>`;
}

/**
 * Attach click handlers to matrix cells after rendering.
 */
export function bindScanMatrix(onSelect) {
  document.querySelectorAll(".scan-cell-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const instrumentId = btn.dataset.instrument;
      const timeframe = btn.dataset.timeframe;
      if (instrumentId && timeframe) onSelect(instrumentId, timeframe);
    });
  });
}
