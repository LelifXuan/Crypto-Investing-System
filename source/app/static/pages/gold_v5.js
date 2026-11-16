import { mountAutomaticRead } from "../ui/automaticRead.js";
// gold-allocation v5 frontend module.
// Goal: visual alignment with the analysis page (market-analysis).
// Backend payload shape unchanged: /api/v1/gold/workbench returns GoldWorkbenchRead
// (see app/schemas/gold_workbench.py:53 and gold.py:300-502).
//
// This module never mutates state outside page-root, never emits inline
// style attributes on elements, and never emits emoji codepoints
// (static test in tests/test_gold_v5_frontend_static.py).
//
// V5 status-mapping philosophy: status codes drive both chip tone and human label,
// mirroring analysis.js' signalTone/signalLabel without modifying the shared core
// (signalTone / signalLabel live inside analysis.js and are not exported).
//
// statusTone(code) is the V5 chip-tone helper used by chipForStatus(). It
// replaces V4's hard-coded chip-warning ternary on the governance strip.

import { api } from "../core/api.js";
import {
  escapeHtml,
  formatNumber,
  impactChip,
  revealStagger,
  setRoot,
  skeletonPhaseStyle,
} from "../core/dom.js";
import { waitForAbortableDelay, waitForPrecomputeTask } from "../core/precompute.js";
import { barDataset, destroyChartsForPage, getSeriesColor, lineDataset, renderChart, scheduleChartBuild } from "../ui/charts.js";
import { renderGovernanceLedger } from "../ui/governanceLedger.js";
import {
  formatSnapshotTime,
  snapshotFreshnessDetail,
  availabilityOf,
  AVAILABILITY,
  freshnessLabel,
} from "../core/freshness.js";
import { referenceRsi } from "./analysisMaturity.js";

const CHART_PREFIX = "gold-chart-";

let controller = null;
const goldDisclosures = { policy: false, sources: false };
let latestData = null;
let automaticRead = null, goldReadPending = false, lastReadSignature = null;
let loadVersion = 0;
let initialGoldRevealPlayed = false;

// ----- Status-code tone mapping (V5 replaces V4's hard-coded chip-neutral / chip-warning).
const STATUS_TONE_MAP = {
  EXECUTE: "bullish",
  READY_FIXED_ADD: "bullish",
  STRATEGIC_WITHIN_RANGE: "bullish-soft",
  STRATEGIC_UNDERWEIGHT: "neutral",
  STRATEGIC_OVERWEIGHT_NO_SELL: "neutral",
  WAIT_DRAWDOWN: "neutral",
  SETUP_FORMING: "neutral",
  COOLDOWN: "neutral",
  ALREADY_EXECUTED: "neutral",
  CASH_CHECK_REQUIRED: "neutral",
  MACRO_CHECK_REQUIRED: "neutral",
  MACRO_CLEAR: "neutral",
  PAUSED_BY_EXPLICIT_PORTFOLIO_POLICY: "warning",
  LIQUIDITY_SHOCK: "warning",
  BLOCKED_INVALID_AMOUNT: "bearish-soft",
  BLOCKED_INVALID_FIXED_AMOUNT: "bearish-soft",
  BLOCKED_STALE_QUOTE: "bearish-soft",
  BLOCKED_INSUFFICIENT_CASH: "bearish-soft",
  BLOCKED_OVERWEIGHT: "bearish-soft",
  BLOCKED_LIQUIDITY_SHOCK: "bearish",
  DATA_DEGRADED: "bearish",
  NO_POLICY: "neutral",
  DEFAULT: "neutral",
};

function toneForStatus(code) {
  return STATUS_TONE_MAP[code] || STATUS_TONE_MAP.DEFAULT;
}

function labelForStatus(code) {
  const m = {
    EXECUTE: "建议执行",
    READY_FIXED_ADD: "建议加仓",
    STRATEGIC_WITHIN_RANGE: "区间内",
    STRATEGIC_UNDERWEIGHT: "低于目标",
    STRATEGIC_OVERWEIGHT_NO_SELL: "高于上限",
    WAIT_DRAWDOWN: "等待回撤",
    SETUP_FORMING: "确认中",
    COOLDOWN: "冷却中",
    ALREADY_EXECUTED: "今日已执行",
    CASH_CHECK_REQUIRED: "待核实余额",
    MACRO_CHECK_REQUIRED: "宏观待核实",
    MACRO_CLEAR: "冲击未触发",
    PAUSED_BY_EXPLICIT_PORTFOLIO_POLICY: "策略暂停",
    LIQUIDITY_SHOCK: "流动性冲击",
    BLOCKED_INVALID_AMOUNT: "配置无效",
    BLOCKED_INVALID_FIXED_AMOUNT: "配置无效",
    BLOCKED_STALE_QUOTE: "行情过期",
    BLOCKED_INSUFFICIENT_CASH: "现金不足",
    BLOCKED_OVERWEIGHT: "仓位已满",
    BLOCKED_LIQUIDITY_SHOCK: "流动冲击阻断",
    DATA_DEGRADED: "数据降级",
    NO_POLICY: "策略未配置",
  };
  return m[code] || "—";
}

function chipForStatus(code, tooltip = "") {
  return impactChip(toneForStatus(code), tooltip, labelForStatus(code));
}

// 门禁行（renderGateRow）不复用动作动词：TODAY 行的「建议执行/建议加仓」是
// *动作*，门禁行显示的是*门禁状态*（已通过/未触发/已阻断…）。此前两者共用
// labelForStatus，导致「建议执行」在同一张卡里出现两次、用户分不清是重复还是
// 新信息（UI3 审查：黄金操作 chip 区语义混乱）。
function gateLabelForStatus(code) {
  const passed = ["EXECUTE", "READY_FIXED_ADD", "STRATEGIC_WITHIN_RANGE", "ALREADY_EXECUTED"];
  const blocked = [
    "LIQUIDITY_SHOCK",
    "BLOCKED_INVALID_AMOUNT",
    "BLOCKED_INVALID_FIXED_AMOUNT",
    "BLOCKED_STALE_QUOTE",
    "BLOCKED_INSUFFICIENT_CASH",
    "BLOCKED_OVERWEIGHT",
    "BLOCKED_LIQUIDITY_SHOCK",
    "PAUSED_BY_EXPLICIT_PORTFOLIO_POLICY",
  ];
  if (passed.includes(code)) return "已通过";
  if (blocked.includes(code)) return "已阻断";
  if (code === "CASH_CHECK_REQUIRED") return "待核实";
  if (code === "MACRO_CHECK_REQUIRED") return "待核实";
  if (code === "MACRO_CLEAR") return "未触发";
  if (code === "DATA_DEGRADED") return "数据不足";
  if (code === "SETUP_FORMING") return "确认中";
  if (code === "NO_POLICY") return "策略未配置";
  if (code === "WAIT_DRAWDOWN") return "未触发";
  return "待核实";
}

// ----- Governance freshness mapping (source_manifest freshness_state → label/text).
function labelForFreshness(state) {
  switch (state) {
    case "fresh":
      return "已就绪";
    case "stale":
      return "已过期";
    case "degraded":
      return "降级中";
    case "missing":
      return "数据缺失";
    default:
      return "未知";
  }
}

// ----- Numeric helpers
// Amounts are denominated in the policy's own currency
// (gold_policy_versions.base_currency), so the unit comes from the payload
// rather than a hard-coded 元. The configured policy reports in USD, and
// labelling a USD 500 order "500 元" misstates the size of the action.
const CURRENCY_LABELS = { CNY: "元", RMB: "元" };

function currencyLabel(code) {
  const key = String(code ?? "").trim().toUpperCase();
  if (!key) return "";
  return CURRENCY_LABELS[key] || key;
}

function money(v, _digits, currency) {
  // null / "" mean "no amount yet". Number(null) is 0, so without this guard a
  // missing amount rendered as a real "0" order instead of "—" — the same
  // coercion rule monitoring.js's macroDisplayValue documents.
  if (v === null || v === undefined || v === "") return "—";
  const raw = String(v).trim();
  if (!/^-?\d+(?:\.\d+)?$/.test(raw)) return "—";
  const [whole, fraction] = raw.split(".");
  const amount = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction ? `.${fraction}` : "");
  const label = currencyLabel(currency);
  return label ? `${amount} ${escapeHtml(label)}` : amount;
}

// ----- Subtitle / macro availability.

// ----- Render functions ----------------------------------------------------

function renderHero(data) {
  // Backend payload (see gold.py:466-486) ships market_scenarios as both
  //   active_scenario   (string — primary label)
  //   active_scenarios  (string[] — full ordered list, may contain extras
  //                       like LIQUIDITY_SHOCK that override the primary)
  // We read both: active_scenario drives the subtitle; active_scenarios
  // powers the optional LIQUIDITY_SHOCK chip.
  const activeList = data?.market_scenarios?.active_scenarios || [];
  const active = activeList[0] || null;
  const setupRequired = data?.snapshot?.status === "setup_required";
  const liquidityState = data?.market_scenarios?.liquidity_state || "unknown";
  const subtitle = setupRequired
    ? "尚未配置组合策略。请在下方表单填写并保存，保存后本页自动刷新。"
    : active === "LIQUIDITY_SHOCK"
      ? "宏观判断: 流动性冲击"
      : liquidityState === "clear"
        ? "宏观判断: 流动性冲击未触发"
        : "宏观数据待核实";
  const shock = activeList.includes("LIQUIDITY_SHOCK");
  const observed = new Date(data?.snapshot?.observed_at || "");
  const clock = Number.isFinite(observed.getTime()) ? `快照 ${observed.toISOString().slice(0, 19).replace("T", " ")} UTC` : "快照时间未提供";

  return `
    <section class="gold-hero">
      <article class="card analysis-hero-card">
        <div class="card-head-inline">
          <div>
            ${setupRequired ? "" : `<p class="gold-page-sub">${escapeHtml(subtitle)}</p>`}
            ${
              shock
                ? '<p class="gold-page-sub">' +
                  impactChip("warning", "流动性冲击下固定加仓已阻断", "流动性冲击") +
                  "</p>"
                : ""
            }
          </div>
          <div class="gold-refresh-stack"><small>${escapeHtml(clock)}</small></div>
        </div>
      </article>
    </section>
  `;
}

function renderChartCard(chartId, eyebrow, title) {
  return `
    <article class="card gold-chart-card" id="${chartId}">
      <div class="card-head-inline">
        <p class="gold-card-title">${escapeHtml(title)}</p>
      </div>
      <div class="chart-wrap">
        <canvas id="gold-canvas-${chartId.replace(CHART_PREFIX, "")}" role="img" aria-label="${escapeHtml(title)}"></canvas>
      </div>
    </article>
  `;
}

// 2026-11-11（批次2）：过期快照的图表网格降级。
//
// 设计取舍：过期数据**仍然绘制**（用户需要查阅历史），但整块网格必须让人一眼
// 看出这不是当前数据。因此用 data-availability + 一条不可折叠的水印，而不是
// 模态遮罩（遮罩会挡住查阅，与本页「配置参考」的定位冲突）。
//
// 降级只做在容器上（canvas 单独降饱和），不逐个改 series 计算——样本数判断
// （readySeries）本身是正确的，与新鲜度是两件事。
function renderChartGrid(token, stalenessNote = "", availability = AVAILABILITY.READY) {
  const stale = Boolean(stalenessNote);
  return `
    ${token?.history_interrupted ? '<p class="gold-chart-history-note">历史日线存在缺口、异常或来源变化，仅展示最近连续同源部分。</p>' : ""}
    <section class="gold-chart-grid" data-availability="${escapeHtml(availability)}">
      ${stale ? `<p class="gold-chart-stale-banner" role="status">${escapeHtml(stalenessNote)}；下列图表仅供查阅历史，不代表当前判断。</p>` : ""}
      ${renderChartCard("gold-chart-price", "TREND", "价格与均线")}
      ${renderChartCard("gold-chart-vegas", "STRUCTURE", "VEGAS 通道")}
      ${renderChartCard("gold-chart-macd", "MOMENTUM", "MACD")}
      ${renderChartCard("gold-chart-volume", "VOLUME", "成交量")}
      ${renderChartCard("gold-chart-bollinger", "VOLATILITY", "BOLL · %B(20,2)")}
      ${renderChartCard("gold-chart-rsi", "MOMENTUM", "RSI(14)")}
    </section>
  `;
}

// ----- Spot DCA — top-down refactor (4 stacked blocks per spec §2.3) -------

function renderWeightRow(strategic) {
  const state = strategic?.allocation_state || "DATA_DEGRADED";
  const cur = Number(strategic?.current_weight);
  const max = Number(strategic?.target_max);
  const fill = Number.isFinite(cur) && Number.isFinite(max) && max > 0 ? Math.min(100, (cur / max) * 100) : 0;
  // We cannot inject <script> via innerHTML — browsers won't execute it.
  // Encode the fill percentage into a data-fill attribute and let the
  // post-mount pass in renderGoldV5() apply it via CSS custom property.
  return `
    <div class="gold-weight-row">
      <div class="gold-card-title">当前 / 目标</div>
      <div class="gold-weight-bar"><div class="gold-weight-fill" data-fill="${fill.toFixed(1)}"></div></div>
      ${chipForStatus(state, "策略权重带:低于区间触发基础定投")}
    </div>
  `;
}

function decisionAmountForDisplay(decision) {
  const unavailable = ["CASH_CHECK_REQUIRED", "BLOCKED_STALE_QUOTE", "MACRO_CHECK_REQUIRED", "DATA_DEGRADED", "NO_POLICY"];
  return unavailable.includes(decision?.status) ? null : decision?.amount;
}

function renderFormulaBox(base, dip, currency) {
  // V4 had inline font-size:10px labels; V5 spec bumps to 13/18 (styles.css .gold-formula-item).
  const baseAmount = decisionAmountForDisplay(base);
  const dipAmount = decisionAmountForDisplay(dip);
  return `
    <div class="gold-formula-box">
      <div class="gold-formula-item"><span>基础定投</span><b>${money(baseAmount, 0, currency)}</b></div>
      <div class="gold-formula-item"><span>回撤加仓</span><b>${money(dipAmount, 0, currency)}</b></div>
    </div>
  `;
}

function renderGateRow(num, label, chipCode, hint, displayLabel = gateLabelForStatus(chipCode)) {
  return `
    <div class="gold-gate-row">
      <div>
        <span class="gold-gate-num">${num}</span>
        <span class="gold-card-title">${escapeHtml(label)}</span>
      </div>
      ${impactChip(toneForStatus(chipCode), hint, displayLabel)}
    </div>
  `;
}

function renderRecommendRow(base, dip, currency, total, executionPriceBasis) {
  // 2026-10-11（黄金指引批）：NO_POLICY 不再渲染成 "— —" 死胡同——
  // 指向下方策略表单，保存后 TODAY 行才接管显示。
  if (base?.status === "NO_POLICY" && dip?.status === "NO_POLICY") {
    return `
      <div class="gold-recommend-row">
        <div>
          <span class="gold-recommend-label">今日建议金额</span>
          <div class="gold-recommend-amount">—</div>
          <p class="gold-no-policy-hint">尚未配置组合策略：在页面底部表单保存后，这里会给出今日定投动作与黄金坑加仓判断。</p>
        </div>
        ${chipForStatus("NO_POLICY", "保存策略后解锁今日动作")}
      </div>
    `;
  }
  const code = base?.status === "EXECUTE"
    ? "EXECUTE"
    : (dip?.status === "READY_FIXED_ADD" ? "READY_FIXED_ADD" : base?.status);
  // 2026-11-16 时间口径修复：可执行建议必须交代执行参考价来源。
  // daily_bar_preview = 服务端仅靠日线决策窗口（今天/昨天）放行——XAUT 没有
  // 带可信时间戳的实时报价，日线不能当成实时执行价，因此「建议执行」旁
  // 必须提示执行前核对实时报价与费用（session-handoff-20261111.md 优先项 2：
  // 不得让「旧数据」与「建议执行 500 USD」在同屏无解释共存）。
  const actionable = code === "EXECUTE" || code === "READY_FIXED_ADD";
  const previewNote = actionable && executionPriceBasis === "daily_bar_preview"
    ? `<p class="gold-recommend-note">按最近日线预览价评估；执行前请核对实时报价与费用。</p>`
    : "";
  return `
    <div class="gold-recommend-row">
      <div>
        <span class="gold-recommend-label">今日建议金额</span>
        <div class="gold-recommend-amount">${money(total ?? decisionAmountForDisplay(base), 0, currency)}</div>
        ${previewNote}
      </div>
      ${chipForStatus(code, actionable && executionPriceBasis === "daily_bar_preview" ? "日线预览价评估，执行前核对实时报价" : "今日最优基础动作")}
    </div>
  `;
}

// ----- 市场方向（多空）—— 2026-10-11（黄金指引批） -----
// 此前整页没有任何多空结论：只有定投金额与门禁状态码。方向是市场级
// 判断（趋势/动量/衍生品三驱动投票），不依赖用户 policy，setup_required
// 状态下也必须给出；数据未就绪时如实渲染"数据积累中"，禁止编造方向。
const DIRECTION_TONES = { LONG: "bullish", SHORT: "bearish", NEUTRAL: "neutral" };
const DIRECTION_LABELS = { LONG: "偏多", SHORT: "偏空", NEUTRAL: "中性观望" };
const DIRECTION_HINTS = {
  LONG: "趋势/动量/衍生品多数驱动指向多头",
  SHORT: "趋势/动量/衍生品多数驱动指向空头",
  NEUTRAL: "驱动票距不足，建议观望等待方向成形",
};
const VOTE_LABELS = { bull: "偏多", bear: "偏空", neutral: "中性", missing: "待数据" };
const CONFIDENCE_LABELS = { high: "高", medium: "中", low: "低" };

function directionVoteChip(vote, detail) {
  const tone = vote === "bull" ? "bullish" : vote === "bear" ? "bearish" : "neutral";
  return impactChip(tone, detail, VOTE_LABELS[vote] || "待数据");
}

function renderMarketDirection(data) {
  const direction = data?.market_direction || {};
  const drivers = Array.isArray(direction.drivers) ? direction.drivers : [];
  const notes = Array.isArray(direction.notes) ? direction.notes : [];
  const missing = Array.isArray(direction.missing) ? direction.missing : [];
  const hasDirection = Boolean(direction.direction);
  const confidence = CONFIDENCE_LABELS[direction.confidence] || "—";
  const verdictChip = hasDirection
    ? impactChip(
        DIRECTION_TONES[direction.direction],
        DIRECTION_HINTS[direction.direction] || "",
        DIRECTION_LABELS[direction.direction] || "—",
      )
    : impactChip("neutral", "关键输入未就绪时不给方向（不编造结论）", "数据积累中");
  const verdictMeta = hasDirection
    ? `<p class="gold-direction-meta">置信度 ${escapeHtml(confidence)} · 净票 ${direction.score > 0 ? "+" : ""}${escapeHtml(String(direction.score ?? 0))}/3</p>`
    : `<p class="gold-direction-meta">缺少：${escapeHtml(missing.join("、") || "市场数据")}</p>`;
  const driverRows = drivers
    .map(
      (driver) => `
        <div class="gold-direction-driver">
          <span class="gold-direction-driver-name">${escapeHtml(driver.name || "—")}</span>
          ${directionVoteChip(driver.vote, driver.detail || "")}
          <span class="gold-direction-driver-detail">${escapeHtml(driver.detail || "")}</span>
        </div>
      `,
    )
    .join("");
  const noteLines = notes
    .map((note) => `<p class="gold-direction-note">${escapeHtml(note)}</p>`)
    .join("");
  return `
    <article class="card gold-workbench-card gold-direction-card" data-direction="${escapeHtml(direction.direction || "none")}">
      <div class="gold-direction-layout">
        <div class="gold-direction-verdict">
          <h3 class="gold-card-title">市场多空方向</h3>
          <div class="gold-direction-chip">${verdictChip}</div>
          ${verdictMeta}
        </div>
        <div class="gold-direction-drivers">
          ${driverRows}
          ${noteLines}
        </div>
      </div>
    </article>
  `;
}

// 加仓确认清单：把「为什么还在等」展开为当前值 vs 阈值的差距展示。
// WAIT_DRAWDOWN / SETUP_FORMING 不再是死胡同状态码——用户能看到每一项
// 确认的距离（阈值与 gold.py _gold_confirmations_passed 同源）。
function renderDipChecklist(dip) {
  const checks = Array.isArray(dip?.confirmation_checks) ? dip.confirmation_checks : [];
  if (!checks.length) return "";
  const available = checks.filter((check) => check.current != null && Number.isFinite(Number(check.current)));
  const passed = available.filter((check) => check.passed).length;
  const missing = checks.length - available.length;
  const drawdown = dip?.drawdown_60d == null ? NaN : Number(dip.drawdown_60d);
  const threshold = dip?.drawdown_threshold == null ? NaN : Number(dip.drawdown_threshold);
  let distanceLine = "";
  if (Number.isFinite(drawdown) && Number.isFinite(threshold)) {
    const gap = Math.max(0, threshold - Math.abs(drawdown));
    distanceLine =
      dip?.status === "WAIT_DRAWDOWN" && gap > 0
        ? `<p class="gold-dip-distance">距触发：60 日回撤 ${formatNumber(Math.abs(drawdown) * 100, 1)}%，阈值 ${formatNumber(threshold * 100, 1)}%——还差 ${formatNumber(gap * 100, 1)} 个百分点。</p>`
        : `<p class="gold-dip-distance">60 日回撤 ${formatNumber(Math.abs(drawdown) * 100, 1)}% / 阈值 ${formatNumber(threshold * 100, 1)}%。</p>`;
  }
  const rows = checks
    .map((check) => {
      // 阈值展示由后端统一格式化（threshold_display，如 "≤ -2%"），
      // 避免前端出现 -0.00479671 式长小数（UI3 量纲规范）。
      const known = check.current != null && Number.isFinite(Number(check.current));
      const currentText = !known
        ? "数据积累中"
        : `${check.display} / ${check.threshold_display ?? `${check.comparison === "gte" ? "≥" : "≤"} ${check.threshold}`}`;
      return `
        <div class="gold-dip-check${known && check.passed ? " is-passed" : ""}">
          <span class="gold-dip-check-label">${escapeHtml(check.label)}</span>
          <span class="gold-dip-check-value">${escapeHtml(currentText)}</span>
          ${impactChip(known && check.passed ? "bullish" : "neutral", "", known ? (check.passed ? "通过" : "未达") : "待核实")}
        </div>
      `;
    })
    .join("");
  return `
    <div class="gold-dip-checklist">
      <div class="gold-card-title">加仓确认清单（${passed}/${checks.length} 通过${missing ? `，${missing} 项待核实` : ""}）</div>
      ${distanceLine}
      ${rows}
    </div>
  `;
}

function renderSpotDca(data) {
  const strategic = data?.strategic_allocation || {};
  const base = data?.base_dca || {};
  const dip = data?.dip_add || {};
  const currency = data?.portfolio?.base_currency;
  const drawdownCode = dip?.status || "DATA_DEGRADED";
  const dipLabel = drawdownCode === "READY_FIXED_ADD" ? "已通过" : labelForStatus(drawdownCode);
  const dipNotice = drawdownCode === "COOLDOWN" && dip?.cooldown_until
    ? `<p class="gold-dip-distance">加仓冷却至 ${escapeHtml(dip.cooldown_until)} 00:00 UTC，之后重新评估。</p>`
    : drawdownCode === "DATA_DEGRADED" && dip?.action_now
      ? `<p class="gold-dip-distance">${escapeHtml(dip.action_now)}</p>`
      : "";
  // This gate describes macro evidence only; cash or base-DCA status cannot
  // stand in for the independent liquidity assessment.
  const macroCode = data?.market_scenarios?.active_scenarios?.includes("LIQUIDITY_SHOCK")
    ? "LIQUIDITY_SHOCK"
    : data?.market_scenarios?.liquidity_state === "clear" ? "MACRO_CLEAR" : "MACRO_CHECK_REQUIRED";
  return `
    <article class="card gold-workbench-card gold-spot-dca">
      <div class="card-head-inline">
        <h3 class="gold-card-title">战略配置与今日动作</h3>
      </div>
      <div class="gold-dca-overview">
        ${renderRecommendRow(base, dip, currency, data?.total_recommended_amount, data?.execution_price_basis)}
        ${renderWeightRow(strategic)}
      </div>
      <div class="gold-dca-detail-grid">
        ${renderFormulaBox(base, dip, currency)}
        <div class="gold-dca-gates">
          ${renderGateRow("①", "加仓状态", drawdownCode, "综合行情、冷却期、仓位、现金、宏观、回撤及确认", dipLabel)}
          ${renderGateRow("②", "宏观门禁", macroCode, "宏观与流动性风险用于评估回撤加仓")}
        </div>
      </div>
      ${dipNotice}
      ${renderDipChecklist(dip)}
    </article>
  `;
}

// ----- Contract Reference — top-down refactor (3 blocks per spec §2.4) -----

function miniCard(label, value, kind = "raw") {
  // kind: "price" → 2dp · "ratio" → percent with 2dp (+/-, signed)
  //       "percent" → 2dp no sign · "integer" → 0dp · "raw" → unchanged.
  // Numbers from the backend arrive as decimal strings (drawdown,
  // ema20_distance) or float dumps (funding rate, oi_change_4w). The
  // old implementation dumped the raw string into the DOM, which
  // produced ``-0.004886184782353185`` on screen — readable as a
  // typo, not as a percent. We coerce to Number and pick a sensible
  // precision per metric family. Strings we cannot parse fall back
  // to the original rendering.
  const present = value != null && value !== "" && value !== "数据积累中";
  const cls = present ? "is-effective" : "is-insufficient";
  let display;
  if (!present) {
    display = "数据积累中";
  } else {
    const num = Number(value);
    if (!Number.isFinite(num)) {
      display = String(value);
    } else if (kind === "price") {
      display = formatNumber(num, 2);
    } else if (kind === "ratio") {
      display = `${num >= 0 ? "+" : ""}${formatNumber(num * 100, 2)}%`;
    } else if (kind === "percent") {
      display = `${formatNumber(num * 100, 2)}%`;
    } else if (kind === "integer") {
      display = formatNumber(num, 0);
    } else if (kind === "decimal4") {
      // UI3 量纲规范：非比率小数最多 4 位，禁止 0.014492753623188406 式长小数。
      display = formatNumber(num, 4);
    } else {
      display = String(value);
    }
  }
  return `
    <div class="gold-mini-card ${cls}">
      <p class="eyebrow">${escapeHtml(label)}</p>
      <strong>${escapeHtml(display)}</strong>
    </div>
  `;
}

function renderPriceBanner(tech) {
  return `
    <div class="gold-price-banner">
      <div class="gold-price-value">${tech?.price != null ? formatNumber(Number(tech.price), 2) : "—"}</div>
      ${impactChip(
        tech?.updated_at ? "bullish-soft" : "bearish-soft",
        tech?.updated_at ? "最新行情已就绪" : "行情过期",
        tech?.updated_at ? "已收盘" : "等待"
      )}
    </div>
  `;
}

function renderContractRef(data) {
  const tech = data?.technical_summary || {};
  const deriv = data?.derivatives || {};
  return `
    <article class="card gold-workbench-card gold-contract-ref">
      <div class="card-head-inline">
        <h3 class="gold-card-title">合约参考</h3>
        ${renderPriceBanner(tech)}
      </div>
      <div class="gold-mini-grid">
        ${miniCard("MA50", tech?.ma50, "price")}
        ${miniCard("MA200 / SMA200", tech?.sma200, "price")}
        ${miniCard("60 日回撤", tech?.drawdown_60d, "ratio")}
        ${miniCard("EMA20 距离", tech?.ema20_distance, "ratio")}
        ${miniCard("OI 4 周变化", deriv?.oi_change_4w, "ratio")}
        ${miniCard("资金费率", deriv?.funding_rate, "ratio")}
        ${miniCard("COT 净投机", deriv?.cot_net_spec_percentile, "decimal4")}
        ${miniCard("未平仓", deriv?.open_interest, "integer")}
      </div>
    </article>
  `;
}

// ----- Governance — compact source ledger --------------------------------

function formatSourceAge(seconds) {
  // 2026-11-16（金融审查 P1-2）：age_seconds=null 表示「年龄未知」。此前
  // Number(null)===0 绕过 isFinite 防御落入「0 秒前更新」——与被修复的
  // 日线伪 0 秒同族的伪造新鲜度。null/空值/非法值一律「更新时间待确认」。
  if (seconds == null || seconds === "") return "更新时间待确认";
  const value = Number(seconds);
  if (!Number.isFinite(value) || value < 0) return "更新时间待确认";
  if (value < 60) return `${Math.round(value)} 秒前更新`;
  if (value < 3600) return `${Math.round(value / 60)} 分钟前更新`;
  if (value < 86400) return `${Math.round(value / 3600)} 小时前更新`;
  return `${Math.round(value / 86400)} 天前更新`;
}

function governanceSourceItem(manifest, label, sourceKey) {
  const entry = (manifest || []).find((s) => s?.source_key === sourceKey);
  const state = entry?.freshness_state || "missing";
  return {
    label,
    value: entry ? labelForFreshness(state) : "未配置",
    detail: entry ? formatSourceAge(entry.age_seconds) : "尚未接入数据源",
    state,
  };
}

// 2026-11-11（用户可用性优化 批次2）：黄金页可用性判定。
//
// 修复的缺陷：此前 `ready = !!observed` 只看「有没有日期」，于是 12 天前的快照
// 被标成 fresh，五张图照常鲜艳绘制，用户会把旧均线排列当成当前判断依据。
//
// 这里把三件事分开：
//   - availability：数据能不能用于当前判断（走 core/freshness 唯一口径）
//   - 图表是否绘制：有数据就画（历史仍可查阅），但过期必须降级呈现
//   - 建议金额：仍由服务端 BLOCKED_STALE_QUOTE 决定（本函数不碰交易结论）
function goldAvailability(data) {
  const snapshot = data?.snapshot || {};
  const observed = snapshot.observed_at || null;
  // 2026-11-16 时间口径修复：展示层 TTL 是「数据源契约」——XAUT 是日线
  // 数据源（一 bar/日），契约窗口由服务端 quote_display_ttl_seconds 透传
  // （= 86400，与 core/freshness.js 的 24h「旧快照」上限同口径）。policy
  // 自带的秒级延迟 TTL 是「执行报价契约」，专供服务端决策门禁用，不是
  // 展示新鲜度契约；此前误用它当展示 TTL，导致日线正常更新时图表也被
  // 打上旧快照水印（session-handoff-20261111.md 优先项 2 的口径分歧）。
  const ttlRaw = Number(snapshot.quote_display_ttl_seconds ?? 86400);
  const ttlSeconds = Number.isFinite(ttlRaw) && ttlRaw > 0 ? ttlRaw : undefined;
  return availabilityOf({
    observedAt: observed,
    // 有观测时间就说明「有数据」：过期与否交给 TTL 判。
    hasData: Boolean(observed),
    building: snapshot.status === "building" || data?.refresh_state === "building",
    // 注意不要把 quote_usable === false 映射成 verifying：
    // 该标志的语义是「报价失效（太旧/时间无效）」，正是 stale，不是 unverified。
    // unverified 应留给「数据新但来源或口径未核验」的情况，黄金页目前
    // 不产生这种状态，因此这里不传 verifying。
    ttlSeconds,
  });
}

/** 过期/未核验快照的可见水印文案；ready 时返回空串。 */
function goldStalenessNote(data, availability) {
  if (availability === AVAILABILITY.READY || availability === AVAILABILITY.MISSING
    || availability === AVAILABILITY.PENDING) return "";
  const observed = data?.snapshot?.observed_at || null;
  // snapshotFreshnessDetail 自身已经会产出「旧快照 · X 前更新」，
  // 所以这里不再前置「旧数据 ·」，否则会出现「旧数据 · 旧快照 · 14 天前更新」。
  return observed ? snapshotFreshnessDetail(observed) : "旧数据，时间不可核验";
}

function governanceSnapshotItem(observed, availability) {
  const ready = availability === AVAILABILITY.READY;
  const present = availability !== AVAILABILITY.MISSING && availability !== AVAILABILITY.PENDING;
  return {
    label: "快照时间",
    value: present ? formatSnapshotTime(observed) : "等待快照",
    // UI3-COPY-002: 新旧程度统一走 core/freshness.js 的 TTL→措辞映射。
    detail: present ? snapshotFreshnessDetail(observed) : "尚未生成有效快照",
    // 只有 ready 才算 fresh；过期/未核验必须落到 cached/expired，
    // 不能像此前那样「有日期就写 fresh」。
    state: ready ? "fresh" : present ? (availability === AVAILABILITY.UNVERIFIED ? "error" : "expired") : "missing",
    slot: "snapshot",
  };
}

function renderGovernance(data) {
  const manifest = data?.source_manifest || [];
  const observed = data?.snapshot?.observed_at || "—";
  const availability = goldAvailability(data);
  const sourceKeys = ["gold_policy", "gold_spot_quote", "gold_derivatives"];
  const readyCount = sourceKeys.filter((sourceKey) => (
    manifest.find((entry) => entry?.source_key === sourceKey)?.freshness_state === "fresh"
  )).length;
  const items = [
    governanceSourceItem(manifest, "策略配置", "gold_policy"),
    governanceSourceItem(manifest, "XAUT 行情", "gold_spot_quote"),
    governanceSourceItem(manifest, "衍生品", "gold_derivatives"),
    governanceSnapshotItem(observed, availability),
  ];
  return renderGovernanceLedger({
    variant: "gold",
    readyCount,
    totalCount: items.length,
    items,
  });
}

// ----- Top-level render ----------------------------------------------------

function renderChartGridEmptyState(data, reason = null) {
  const isError = !data || data.status === "error" || data.detail;
  const interrupted = data?.chart_series_or_chart_token?.history_interrupted;
  const state = reason || (isError ? "unavailable" : interrupted ? "invalid" : "missing");
  const copy = {
    missing: ["暂无黄金日线", "数据就绪后图表会显示。"],
    unavailable: ["图表数据暂不可读", "系统会继续重试，也可刷新页面。"],
    invalid: ["图表数据异常", "行情记录不完整，暂不显示图表。"],
  };
  const [title, message] = copy[state];
  return `
    <section class="gold-chart-grid gold-chart-grid-empty" data-gold-chart-state="${state}" role="status" aria-live="polite">
      <div class="card gold-chart-card is-empty">
        <div class="card-head-inline">
          <p class="gold-card-title">${escapeHtml(title)}</p>
        </div>
        <div class="gold-chart-empty-body">
          <p>${escapeHtml(message)}</p>
        </div>
      </div>
    </section>
  `;
}

function showGoldChartFailure(reason) {
  const grid = document.querySelector(".gold-chart-grid");
  if (grid) grid.outerHTML = renderChartGridEmptyState(null, reason);
}

function renderShell(data) {
  // Chart capability gate: only emit the 5 chart cards when the workbench
  // response actually carries a chart token with a non-zero candle count.
  // Without the gate, 5 empty <canvas> elements render on every cold load —
  // and when the API returns an error the canvases sit empty forever with no
  // user-visible message.
  const chartToken = data && data.chart_series_or_chart_token;
  const hasChartSeries = !!(chartToken && chartToken.path && (chartToken.count || 0) > 0);
  // 2026-11-11（批次2）：有数据就画（历史可查阅），但过期必须降级标记。
  const availability = goldAvailability(data);
  const stalenessNote = goldStalenessNote(data, availability);
  return `
    <section class="gold-cockpit-header" aria-label="黄金配置决策概览">
      ${renderHero(data)}
      <section class="gold-workbench-grid">
        ${renderMarketDirection(data)}
        ${renderSpotDca(data)}
        ${renderContractRef(data)}
      </section>
    </section>
    ${hasChartSeries ? renderChartGrid(chartToken, stalenessNote, availability) : renderChartGridEmptyState(data)}
    <details class="gold-data-details" data-gold-disclosure="sources" ${goldDisclosures.sources ? "open" : ""}>
      <summary>数据来源</summary>${renderGovernance(data)}
    </details>
    ${renderPolicyForm(data)}
  `;
}

// ----- Policy form — the write path for gold_policy_versions ----------------

function policyField(name, label, value, attrs = "") {
  // step="any": spot_price taught us that type=number defaults to step=1 and
  // browsers reject any decimal as "not a valid value". Policy money fields
  // Values are sent as decimal strings; allow decimal input without step=1.
  return `
    <label><span>${escapeHtml(label)}</span><input name="${name}" type="number" step="any" value="${escapeHtml(String(value ?? ""))}" ${attrs}></label>
  `;
}

function renderPolicyForm(data) {
  const policy = data?.policy || {};
  const portfolio = data?.portfolio || {};
  const strategic = data?.strategic_allocation || {};
  const base = data?.base_dca || {};
  const dip = data?.dip_add || {};
  const current = {
    base_currency: policy.base_currency ?? portfolio.base_currency ?? "USD",
    portfolio_total: policy.portfolio_total ?? portfolio.portfolio_total ?? "",
    gold_current_value: policy.gold_current_value ?? portfolio.gold_current_value ?? "",
    available_cash: policy.available_cash ?? portfolio.available_cash ?? "",
    target_min: policy.target_min ?? strategic.target_min ?? "",
    target_max: policy.target_max ?? strategic.target_max ?? "",
    base_dca_amount: policy.base_dca_amount ?? (base.status === "EXECUTE" ? base.amount : ""),
    fixed_dip_add_amount: policy.fixed_dip_add_amount ?? (dip.status === "READY_FIXED_ADD" ? dip.amount : ""),
    cooldown_days: policy.cooldown_days ?? "14",
    quote_max_age_seconds: policy.quote_max_age_seconds ?? "300",
    confirmations_required: policy.confirmations_required ?? dip.confirmations?.required ?? "3",
    drawdown_threshold: policy.drawdown_threshold ?? dip.drawdown_threshold ?? "0.08",
    pause_base_when_overweight: policy.pause_base_when_overweight ?? false,
  };
  const hasPolicy = !!(data?.snapshot?.status === "ok" || portfolio.policy_id);
  return `
    <details class="card gold-policy-form-card" data-gold-disclosure="policy" ${goldDisclosures.policy ? "open" : ""}>
      <summary class="gold-policy-summary">
        <span>配置参数</span>
        ${hasPolicy ? `<span class="chip">${impactChip("neutral", "当前版本", "版本 " + escapeHtml(String(portfolio.policy_version ?? "—")))}</span>` : ""}
        ${hasPolicy ? "" : '<small>未配置</small>'}
      </summary>
      <div class="gold-policy-body">
      <form class="gold-policy-form" id="gold-policy-form" novalidate>
        <fieldset class="gold-policy-section">
          <legend>组合</legend>
          ${policyField("portfolio_total", "组合总值", current.portfolio_total, "min=\"1\" required")}
          ${policyField("gold_current_value", "当前黄金市值", current.gold_current_value, "min=\"0\" required")}
          ${policyField("available_cash", "可用现金（不填则需核实）", current.available_cash, "min=\"0\"")}
          <label><span>计价币种</span><input name="base_currency" value="${escapeHtml(current.base_currency)}" maxlength="16" required></label>
        </fieldset>
        <fieldset class="gold-policy-section">
          <legend>目标权重带</legend>
          ${policyField("target_min", "下限（0-1）", current.target_min, "min=\"0\" max=\"1\" required")}
          ${policyField("target_max", "上限（0-1）", current.target_max, "min=\"0\" max=\"1\" required")}
        </fieldset>
        <fieldset class="gold-policy-section">
          <legend>执行纪律</legend>
          ${policyField("base_dca_amount", "基础定投金额", current.base_dca_amount, "min=\"1\" required")}
          ${policyField("fixed_dip_add_amount", "回撤加仓金额", current.fixed_dip_add_amount, "min=\"1\" required")}
          ${policyField("cooldown_days", "加仓冷却天数", current.cooldown_days, "min=\"0\" max=\"365\"")}
          ${policyField("quote_max_age_seconds", "行情最大延迟秒", current.quote_max_age_seconds, "min=\"30\" max=\"86400\"")}
          ${policyField("confirmations_required", "确认数", current.confirmations_required, "min=\"1\" max=\"10\"")}
          ${policyField("drawdown_threshold", "回撤阈值（0-1）", current.drawdown_threshold, "min=\"0\" max=\"1\"")}
          <label class="gold-policy-check"><input name="pause_base_when_overweight" type="checkbox" ${current.pause_base_when_overweight ? "checked" : ""}><span>高于目标上限时暂停基础定投</span></label>
        </fieldset>
        <div class="gold-policy-actions">
          <button class="button" type="submit"><span>保存策略</span></button>
          <p class="gold-policy-hint" data-policy-hint>保存即追加新版本，历史版本保留；保存后本页自动刷新。</p>
        </div>
      </form>
      </div>
    </details>
  `;
}

function readPolicyForm(form) {
  const get = (name) => form.elements.namedItem(name)?.value;
  const decimal = (name) => {
    const raw = String(get(name) ?? "").trim();
    return raw === "" ? null : raw;
  };
  const num = (name) => {
    const raw = String(get(name) ?? "").trim();
    return raw === "" ? null : Number(raw);
  };
  return {
    base_currency: String(get("base_currency") ?? "USD").trim() || "USD",
    portfolio_total: decimal("portfolio_total"),
    gold_current_value: decimal("gold_current_value"),
    available_cash: decimal("available_cash"),
    target_min: decimal("target_min"),
    target_max: decimal("target_max"),
    base_dca_amount: decimal("base_dca_amount"),
    fixed_dip_add_amount: decimal("fixed_dip_add_amount"),
    cooldown_days: num("cooldown_days") ?? 14,
    quote_max_age_seconds: num("quote_max_age_seconds") ?? 300,
    confirmations_required: num("confirmations_required") ?? 3,
    drawdown_threshold: decimal("drawdown_threshold") ?? "0.08",
    pause_base_when_overweight: !!form.elements.namedItem("pause_base_when_overweight")?.checked,
  };
}

function validatePolicyForm(values) {
  // Client-side mirror of GoldPolicyWriteRequest: fail fast with a readable
  // message instead of round-tripping a 422. The backend remains the gate.
  const errors = [];
  const money = (key, label, { min = 0, required = true } = {}) => {
    const value = values[key];
    if (value === null) {
      if (required) errors.push(`${label}必填`);
      return;
    }
    const numeric = Number(value);
    if (!Number.isFinite(numeric)) errors.push(`${label}必须是数字`);
    else if (numeric < min) errors.push(`${label}不能小于 ${min}`);
  };
  money("portfolio_total", "组合总值", { min: 1 });
  money("gold_current_value", "当前黄金市值");
  if (values.available_cash !== null && !(values.available_cash >= 0)) errors.push("可用现金不能为负");
  money("target_min", "目标下限");
  money("target_max", "目标上限");
  money("base_dca_amount", "基础定投金额", { min: 1 });
  money("fixed_dip_add_amount", "回撤加仓金额", { min: 1 });
  if (values.target_min !== null && values.target_max !== null && Number(values.target_min) > Number(values.target_max)) {
    errors.push("目标下限不能大于上限");
  }
  if (
    values.portfolio_total !== null && values.gold_current_value !== null
    && Number(values.gold_current_value) > Number(values.portfolio_total)
  ) {
    errors.push("当前黄金市值不能超过组合总值");
  }
  return errors;
}

function bindGoldPolicyForm() {
  const form = document.getElementById("gold-policy-form");
  if (!form || form.dataset.bound === "true") return;
  form.dataset.bound = "true";
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const hint = form.querySelector("[data-policy-hint]");
    const values = readPolicyForm(form);
    const errors = validatePolicyForm(values);
    if (errors.length) {
      if (hint) hint.textContent = errors[0];
      return;
    }
    if (hint) hint.textContent = "正在保存…";
    try {
      const saved = await api.saveGoldPolicy(values, { signal: controller.signal, timeoutMs: 12000 });
      if (hint) hint.textContent = `已保存为版本 ${saved?.version ?? "新"}，正在刷新…`;
      await loadData({ force: true });
    } catch (error) {
      if (error?.name === "AbortError") return;
      const detail = error?.detail || error?.message || "保存失败，请稍后重试";
      if (hint) hint.textContent = String(detail);
    }
  }, { signal: controller.signal });
}

function renderGoldLoading() {
  const rows = Array.from({ length: 6 }, () => `
    <div class="gold-loading-row" aria-hidden="true">
      <span class="gold-loading-dot"></span>
      <span class="gold-loading-copy"><i></i><i></i><i></i></span>
    </div>
  `).join("");
  return `
    <article class="card gold-data-loading" role="status" aria-label="正在接入黄金配置数据">
      <div class="gold-loading-head">
        <div>
          <p class="eyebrow">GOLD DATA PIPELINE</p>
          <h2>正在接入黄金配置数据</h2>
        </div>
        <span>同步策略、XAUT 行情与衍生品快照</span>
      </div>
      <div class="gold-loading-grid">${rows}</div>
    </article>
  `;
}

function phaseGoldLoadingSkeleton() {
  document.querySelectorAll(".gold-loading-copy i").forEach((element, index) => {
    const declaration = skeletonPhaseStyle(index);
    const delay = declaration.match(/--skeleton-delay:\s*([^;]+)/)?.[1];
    if (delay) element.style.setProperty("--skeleton-delay", delay);
  });
}

// ----- Data fetching + chart wiring --------------------------------------

function isActiveLoad(version, signal) {
  return !signal?.aborted && controller && !controller.signal.aborted && loadVersion === version;
}

function bindGoldDisclosures() {
  document.querySelectorAll("[data-gold-disclosure]").forEach((node) => {
    if (node.dataset.bound === "true") return;
    node.dataset.bound = "true";
    node.addEventListener("toggle", () => {
      if (node.isConnected) goldDisclosures[node.dataset.goldDisclosure] = node.open;
    }, { signal: controller.signal });
  });
}

async function renderGoldSnapshot(data, version, signal, { forceChart = false } = {}) {
  if (!isActiveLoad(version, signal)) return;
  latestData = data;
  setRoot(renderShell(data), { pageTransition: !initialGoldRevealPlayed });
  applyPostMountStyles();
  if (!initialGoldRevealPlayed) replayPageEnter(version, signal);
  bindGoldDisclosures();
  bindGoldPolicyForm();
  const chartToken = data?.chart_series_or_chart_token;
  if (chartToken?.path && (chartToken.count || 0) > 0) {
    try {
      await renderGoldCharts(data, version, signal, forceChart);
    } catch (err) {
      if (err?.name !== "AbortError" && isActiveLoad(version, signal)) {
        console.warn("[gold_v5] chart render failed", err);
        destroyChartsForPage("gold");
        showGoldChartFailure("unavailable");
      }
    }
  }
  if (!initialGoldRevealPlayed && isActiveLoad(version, signal)) {
    const root = document.getElementById("page-root");
    if (root) {
      revealStagger(root);
      initialGoldRevealPlayed = true;
    }
  }
}

function mergeDerivatives(data, derivatives) {
  const hasData = ["oi_change_4w", "funding_rate", "cot_net_spec_percentile", "open_interest"]
    .some((key) => derivatives?.[key] != null);
  const manifest = [...(data?.source_manifest || [])];
  const index = manifest.findIndex((entry) => entry?.source_key === "gold_derivatives");
  const entry = {
    source_key: "gold_derivatives",
    freshness_state: hasData ? "fresh" : "missing",
    age_seconds: hasData ? 0 : null,
  };
  if (index >= 0) manifest[index] = { ...manifest[index], ...entry };
  else manifest.push(entry);
  return { ...data, derivatives: derivatives || {}, source_manifest: manifest };
}

function patchDerivatives(data, version, signal) {
  if (!isActiveLoad(version, signal)) return;
  latestData = data;
  const contract = document.querySelector(".gold-contract-ref");
  const governance = document.querySelector(".gold-governance");
  if (contract) contract.outerHTML = renderContractRef(data);
  if (governance) governance.outerHTML = renderGovernance(data);
  applyPostMountStyles();
}

async function loadDerivativesEnhancement(baseData, version, signal) {
  try {
    const derivatives = await api.getGoldDerivatives({ signal, timeoutMs: 25000 });
    if (!isActiveLoad(version, signal)) return;
    const merged = mergeDerivatives(latestData || baseData, derivatives);
    patchDerivatives(merged, version, signal);
    // 2026-10-11（UI 全局审查）：方向卡的衍生品票在 workbench 首渲时可能因
    // 后端 LKG 缺失而"待数据"；本函数的并行刷新拿到 OI/资金费率后，若方向
    // 卡的衍生品驱动仍是 missing，则重取一次 workbench 让后端把该票计入
    // （方向合成是轻量计算，重取只多一次已发布快照读取）。
    const needsDirectionRefresh =
      derivatives?.oi_change_4w != null &&
      derivatives?.funding_rate != null &&
      (latestData?.market_direction?.drivers || []).some(
        (driver) => driver?.name === "衍生品" && driver?.vote === "missing",
      );
    if (needsDirectionRefresh) {
      const refreshed = await api.getGoldWorkbench({ force: true, signal, timeoutMs: 8000 });
      if (!isActiveLoad(version, signal)) return;
      latestData = refreshed;
      await renderGoldSnapshot(refreshed, version, signal);
    }
  } catch (error) {
    if (error?.name !== "AbortError") console.warn("[gold_v5] derivatives enhancement failed", error);
  }
}

async function refreshGoldCore(baseData, version, signal, forceRefresh = false) {
  const token = baseData?.chart_series_or_chart_token;
  const needsCoreData = baseData?.technical_summary?.price == null || !(token?.count > 0);
  if (!needsCoreData && !forceRefresh) return;
  try {
    const receipt = await api.precomputeHint({
      current_page: "gold-allocation",
      instrument_id: "xaut-usdt-perp",
      timeframe: "1d",
      view_window: "default",
      visible: true,
      candidates: ["analysis"],
      reason: "gold_workbench_cold_read",
      priority: 2,
    }, { signal });
    const taskKey = receipt?.queued_keys?.find((key) => key.startsWith("analysis:"));
    if (!taskKey) return;
    await waitForPrecomputeTask(taskKey, { signal });
    await waitForAbortableDelay(250, signal);
    const refreshed = await api.getGoldWorkbench({ force: true, signal, timeoutMs: 8000 });
    await renderGoldSnapshot(refreshed, version, signal);
  } catch (error) {
    if (error?.name !== "AbortError") console.warn("[gold_v5] XAUT background refresh failed", error);
  }
}

async function loadData({ force = false, requestCoreRefresh = false, signal: outerSignal, automatic = false } = {}) {
  const version = ++loadVersion;
  const signal = outerSignal ? AbortSignal.any([controller.signal, outerSignal]) : controller?.signal;
  goldReadPending = true;
  // 2026-08-15: dim the existing shell before kicking off the workbench
  // fetch. First call (warming shell mount) has no content yet so the
  try {
    if (typeof api.getGoldWorkbench !== "function") {
      throw new Error("api.getGoldWorkbench is not wired in app/static/core/api.js");
    }
    const data = await api.getGoldWorkbench({ force: force || automatic, signal, timeoutMs: 8000 });
    if (!isActiveLoad(version, signal)) return;
    const signature = JSON.stringify(data);
    const chartNeedsRetry = Boolean(document.querySelector(
      '.gold-chart-grid-empty[data-gold-chart-state="unavailable"], .gold-chart-grid-empty[data-gold-chart-state="invalid"]',
    ));
    if (automatic && signature === lastReadSignature && !chartNeedsRetry) return;
    lastReadSignature = signature;
    // Render the full shell (hero + workbench cards + governance) even when
    // chart data is missing, so verify_pages' real-content selectors
    // (.gold-workbench-grid / .gold-governance-grid) still match and the
    // user sees an explicit empty state instead of a dead page.
    await renderGoldSnapshot(data, version, signal, { forceChart: chartNeedsRetry });
    if (!isActiveLoad(version, signal)) return;
    void loadDerivativesEnhancement(data, version, signal);
    if (requestCoreRefresh || data?.technical_summary?.price == null) {
      void refreshGoldCore(data, version, signal, requestCoreRefresh);
    }
  } catch (err) {
    if (err?.name === "AbortError" || !isActiveLoad(version, signal)) return;
    console.warn("[gold_v5] workbench unavailable:", err && err.message ? err.message : err);
    if (latestData) return false;
    setRoot(renderShell({ snapshot: { status: "error" }, detail: String((err && err.message) || err) }), { pageTransition: true });
    applyPostMountStyles();
    replayPageEnter(version, signal);
    bindGoldDisclosures();
    bindGoldPolicyForm();
    return false;
  } finally { if (loadVersion === version) goldReadPending = false; }
}

/**
 * Replay the SPA page-enter transition against freshly rendered content.
 * main.js applies `.page-transition` once per boot right after the warming
 * shell mounts, then removes it after ~300ms. The workbench request takes
 * seconds, so the real content swap would otherwise be a hard cut. Re-adding
 * the class here (mirroring main.js's reflow + cleanup) fades the new shell in.
 */
function replayPageEnter(version, signal) {
  const root = document.getElementById("page-root");
  if (!root || root.childElementCount === 0) return;
  void root.offsetWidth; // force reflow so the 'from' keyframe plays
  root.classList.add("page-transition");
  setTimeout(() => {
    if (isActiveLoad(version, signal)) root.classList.remove("page-transition");
  }, 300);
}

async function renderGoldCharts(data, version, signal, forceChart = false) {
  destroyChartsForPage("gold");
  const rows = await fetchChartSeries(data?.chart_series_or_chart_token, signal, forceChart);
  if (!isActiveLoad(version, signal)) return;
  if (!rows?.length) {
    showGoldChartFailure("unavailable");
    return;
  }
  // The API keeps decimal prices and quantities exact as strings. Only the
  // chart rendering boundary converts them to JavaScript numbers.
  const chartNumber = (value) => value === null || value === undefined || value === "" ? NaN : Number(value);
  const candles = rows.map((row) => {
    const close = chartNumber(row.close ?? row.c);
    const volume = chartNumber(row.volume ?? row.v);
    return { ...row, close, c: close, volume, v: volume };
  });
  if (candles.some((c) => !Number.isFinite(c.close) || c.close <= 0 || !Number.isFinite(c.volume) || c.volume < 0)) {
    console.warn("[gold_v5] invalid candle values; charts withheld");
    showGoldChartFailure("invalid");
    return;
  }
  // Backend candle rows are { ts_open, open, high, low, close, volume }
  // (ISO-string ts_open serves as the x-axis label; see the workbench chart
  // endpoint in gold.py). Map defensively so legacy shapes still work.
  const labels = candles.map((c) => String(c.ts_open || c.ts || c.timestamp || c.time || ""));
  const priceSeries = candles.map((c) => Number(c.close ?? c.c ?? 0));
  const token = data?.chart_series_or_chart_token;
  const boundedCount = (value) => Number.isInteger(value) && value > 0
    ? Math.min(value, candles.length) : Math.min(220, candles.length);
  const displayStart = candles.length - boundedCount(token?.display_window_count);
  const decisionStart = candles.length - boundedCount(token?.decision_window_count);
  const decisionCandles = candles.slice(decisionStart);
  const fromDecision = (series) => [...Array(decisionStart).fill(null), ...series];
  const trendSeries = {
    ma50: maSeries(candles, 50),
    sma200: maSeries(candles, 200),
    ema20: fromDecision(goldEmaSeries(decisionCandles, 20)),
  };
  const missingTrend = [[20, "EMA20"], [50, "MA50"], [200, "SMA200"]]
    .filter(([period]) => candles.length < period).map(([, label]) => label);
  const trendHead = document.querySelector("#gold-chart-price .card-head-inline");
  if (missingTrend.length && trendHead) {
    const note = document.createElement("small");
    note.className = "gold-chart-note";
    note.textContent = `样本 ${candles.length} 根；不足：${missingTrend.join(" / ")}`;
    trendHead.append(note);
  }
  const missingVegas = [144, 169, 576, 676].filter((period) => candles.length < period);
  const warmingVegas = [144, 169, 576, 676].filter((period) => candles.length >= period
    && candles.length < period + Math.max(2, Math.floor(period / 2)));
  const vegasHead = document.querySelector("#gold-chart-vegas .card-head-inline");
  if ((missingVegas.length || warmingVegas.length) && vegasHead) {
    const note = document.createElement("small");
    note.className = "gold-chart-note";
    const parts = [`样本 ${candles.length} 根`];
    if (missingVegas.length) parts.push(`不足：${missingVegas.join(" / ")}`);
    if (warmingVegas.length) parts.push(`预热：${warmingVegas.join(" / ")}`);
    note.textContent = parts.join("；");
    vegasHead.append(note);
  }
  const macdHead = document.querySelector("#gold-chart-macd .card-head-inline");
  if (candles.length < 34 && macdHead) {
    const note = document.createElement("small");
    note.className = "gold-chart-note";
    note.textContent = "MACD 需 26 根，信号线需 34 根";
    macdHead.append(note);
  }

  // renderChart signature: renderChart(key, canvas, config) — canvas must be
  // a real DOM element. analysis.js:1242-1256 follows the same pattern.
  const renderInto = (key, config) => {
    if (displayStart) {
      config.data.labels = config.data.labels.slice(displayStart);
      config.data.datasets = config.data.datasets.map((dataset) => {
        const sliced = { ...dataset, data: dataset.data.slice(displayStart) };
        for (const field of ["backgroundColor", "borderColor", "pointRadius"]) {
          if (Array.isArray(dataset[field])) sliced[field] = dataset[field].slice(displayStart);
        }
        if (Array.isArray(sliced.pointRadius)) sliced.pointRadius = isolatedPointRadii(sliced.data);
        return sliced;
      });
    }
    if (!config.data.datasets.some((dataset) => dataset.data.some(Number.isFinite))) {
      const wrap = document.querySelector(`#gold-chart-${key} .chart-wrap`);
      if (wrap) wrap.innerHTML = '<p class="gold-series-empty">暂无可计算数据（样本不足或指标未定义）。</p>';
      return;
    }
    // PERF-R3: 6 张图逐个入队构建（每帧最多一个），避免同步连建 400ms+ 长任务。
    scheduleChartBuild(() => {
      if (!isActiveLoad(version, signal)) return;
      const canvas = document.getElementById(`gold-canvas-${key}`);
      if (!canvas?.isConnected) {
        console.warn(`[gold_v5] canvas not found for ${key}`);
        return;
      }
      renderChart(`gold-${key}`, canvas, config);
    });
  };

  renderInto("price", {
    type: "line",
    axisProfile: "price",
    data: {
      labels,
      datasets: [
        lineDataset("XAUT", priceSeries, getSeriesColor("XAUT"), { borderWidth: 1.6 }),
        lineDataset("MA50", trendSeries.ma50, getSeriesColor("MA50"), { borderWidth: 1.2, borderDash: [4, 3], pointRadius: isolatedPointRadii(trendSeries.ma50) }),
        lineDataset("SMA200", trendSeries.sma200, getSeriesColor("SMA200"), { borderWidth: 1.2, borderDash: [6, 3], pointRadius: isolatedPointRadii(trendSeries.sma200) }),
        lineDataset("EMA20", trendSeries.ema20, getSeriesColor("EMA20-Gold"), { borderWidth: 1.2, borderDash: [2, 2], pointRadius: isolatedPointRadii(trendSeries.ema20) }),
      ],
    },
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: true } } },
  });
  renderInto("vegas", {
    type: "line",
    axisProfile: "price",
    data: {
      labels,
      datasets: [
        // The VEGAS short line is EMA12, not the raw close (analysis.js:1551
        // and the 知识百科 VEGAS entry both read EMA12 as the line that
        // crosses 快轨/慢轨). Price already has its own TREND card above.
        lineDataset("EMA12", readySeries(emaSeries(candles, 12), 12), getSeriesColor("EMA12"), { borderWidth: 1.6, pointRadius: candles.length === 12 ? 3 : 0 }),
        lineDataset("快轨 144", readySeries(emaSeries(candles, 144), 144), getSeriesColor("MA50"), { borderWidth: 1.8, pointRadius: candles.length === 144 ? 3 : 0 }),
        lineDataset("快轨 169", readySeries(emaSeries(candles, 169), 169), getSeriesColor("MA50"), { fill: "-1", backgroundColor: "rgba(91, 138, 131, 0.10)", borderWidth: 1.8, pointRadius: candles.length === 169 ? 3 : 0 }),
        lineDataset("慢轨 576", readySeries(emaSeries(candles, 576), 576), getSeriesColor("EMA20-Gold"), { borderDash: [7, 4], borderWidth: 1.7, pointRadius: candles.length === 576 ? 3 : 0 }),
        lineDataset("慢轨 676", readySeries(emaSeries(candles, 676), 676), getSeriesColor("EMA20-Gold"), { fill: "-1", backgroundColor: "rgba(124, 95, 176, 0.08)", borderDash: [7, 4], borderWidth: 1.7, pointRadius: candles.length === 676 ? 3 : 0 }),
      ],
    },
    options: { responsive: true, maintainAspectRatio: false },
  });
  const macd = macdSeries(candles, 12, 26, 9);
  const macdLine = readySeries(macd.line, 26);
  const macdSignal = readySeries(macd.signal, 34);
  const macdHistogram = readySeries(macd.hist, 34);
  renderInto("macd", {
    type: "bar",
    axisProfile: "centeredZero",
    data: {
      labels,
      datasets: [
        barDataset("柱状图", macdHistogram, macdHistogram.map((value) => value >= 0 ? "rgba(91, 138, 131, 0.55)" : "rgba(176, 117, 88, 0.48)"), { borderRadius: 2 }),
        lineDataset("MACD", macdLine, getSeriesColor("MA50"), { borderWidth: 1.8, pointRadius: isolatedPointRadii(macdLine) }),
        lineDataset("信号线", macdSignal, getSeriesColor("SMA200"), { borderDash: [6, 4], borderWidth: 1.6, pointRadius: isolatedPointRadii(macdSignal) }),
      ],
    },
    options: { responsive: true, maintainAspectRatio: false },
  });
  renderInto("volume", {
    type: "bar",
    axisProfile: "volume",
    data: {
      labels,
      datasets: [barDataset("Volume", candles.map((c) => c.v ?? c.volume ?? 0), "rgba(91, 138, 131, 0.55)")],
    },
    options: { responsive: true, maintainAspectRatio: false },
  });
  const bollinger = bollingerPctB(candles, 20, 2);
  renderInto("bollinger", {
    type: "line",
    axisProfile: "ratio",
    data: {
      labels,
      datasets: [lineDataset("%B", bollinger, getSeriesColor("%B"), { borderWidth: 1.2, pointRadius: isolatedPointRadii(bollinger) })],
    },
    options: { responsive: true, maintainAspectRatio: false, scales: { y: { suggestedMin: -0.2, suggestedMax: 1.2 } } },
  });
  const rsi = fromDecision(rsiSeries(decisionCandles, 14));
  renderInto("rsi", {
    type: "line",
    axisProfile: "oscillator",
    data: {
      labels,
      datasets: [lineDataset("RSI14", rsi, getSeriesColor("RSI14"), { borderWidth: 1.4, pointRadius: isolatedPointRadii(rsi) })],
    },
    options: { responsive: true, maintainAspectRatio: false, scales: { y: { min: 0, max: 100 } } },
  });
}

async function fetchChartSeries(token, signal, force = false) {
  // token is { snapshot_id, path, count }; the chart endpoint
  // (GET /api/v1/gold/workbench/charts/{snapshot_id}) returns the candles
  // bound to this workbench snapshot: { snapshot_id, observed_at, candles }.
  if (!token?.snapshot_id) return null;
  try {
    const res = await api.getGoldWorkbenchCharts(token.snapshot_id, { signal, force });
    const rows = res?.candles || res?.series || res?.data;
    return Array.isArray(rows) ? rows : null;
  } catch (err) {
    if (err?.name === "AbortError") throw err;
    console.warn("[gold_v5] chart series fetch failed", err);
    return null;
  }
}

function maSeries(candles, n) {
  return candles.map((_, i) => {
    if (i + 1 < n) return null;
    const slice = candles.slice(i - n + 1, i + 1).map((c) => c.c ?? c.close);
    return slice.reduce((s, x) => s + x, 0) / n;
  });
}
function goldEmaSeries(candles, n) {
  const out = Array(candles.length).fill(null);
  if (candles.length < n) return out;
  // The workbench's EMA20 is seeded with the first 20-close SMA.
  let value = candles.slice(0, n).reduce((sum, candle) => sum + candle.close, 0) / n;
  out[n - 1] = value;
  const k = 2 / (n + 1);
  for (let i = n; i < candles.length; i++) {
    value += (candles[i].close - value) * k;
    out[i] = value;
  }
  return out;
}
function readySeries(series, period) {
  return series.map((value, i) => i + 1 >= period ? value : null);
}
function isolatedPointRadii(series) {
  return series.map((value, i) => Number.isFinite(value)
    && !Number.isFinite(series[i - 1]) && !Number.isFinite(series[i + 1]) ? 3 : 0);
}
function emaSeries(candles, n) {
  const k = 2 / (n + 1);
  const out = [];
  let prev = candles[0]?.c ?? candles[0]?.close ?? 0;
  for (let i = 0; i < candles.length; i++) {
    const price = candles[i]?.c ?? candles[i]?.close ?? 0;
    if (i === 0) {
      out.push(prev);
    } else {
      prev = price * k + prev * (1 - k);
      out.push(prev);
    }
  }
  return out;
}

function macdSeries(candles, fastPeriod, slowPeriod, signalPeriod) {
  const fast = emaSeries(candles, fastPeriod);
  const slow = emaSeries(candles, slowPeriod);
  const line = fast.map((value, index) => value - slow[index]);
  const k = 2 / (signalPeriod + 1);
  const signal = [];
  let previous = line[0] || 0;
  line.forEach((value, index) => {
    previous = index === 0 ? value : value * k + previous * (1 - k);
    signal.push(previous);
  });
  return { line, signal, hist: line.map((value, index) => value - signal[index]) };
}
function rsiSeries(candles, n) {
  const closes = candles.map((candle) => {
    const raw = candle.c ?? candle.close;
    return raw === undefined || raw === null || raw === "" ? NaN : Number(raw);
  });
  return referenceRsi(closes, n);
}
function bollingerPctB(candles, n, k) {
  const out = [];
  for (let i = 0; i < candles.length; i++) {
    if (i < n - 1) { out.push(null); continue; }
    const slice = candles.slice(i - n + 1, i + 1).map((c) => c.c ?? c.close ?? 0);
    const mean = slice.reduce((s, x) => s + x, 0) / n;
    const sd = Math.sqrt(slice.reduce((s, x) => s + (x - mean) ** 2, 0) / n);
    if (!Number.isFinite(sd) || sd === 0) { out.push(null); continue; }
    const last = candles[i].c ?? candles[i].close ?? 0;
    out.push((last - (mean - k * sd)) / (2 * k * sd));
  }
  return out;
}
// ----- Post-mount styling helper (avoids inline style attributes) ----------

function applyPostMountStyles() {
  // Apply weight-bar fill width from data-fill attribute set during rendering.
  // We avoid inline style= attributes by using --gold-weight-pct custom property.
  document.querySelectorAll(".gold-weight-fill[data-fill]").forEach((el) => {
    const v = Number(el.getAttribute("data-fill"));
    if (Number.isFinite(v)) el.style.setProperty("--gold-weight-pct", v + "%");
  });
}

// ----- Lifecycle --------------------------------------------------------

export async function renderGoldV5() {
  goldDisclosures.policy = false; goldDisclosures.sources = false;
  controller?.abort?.();
  controller = new AbortController();
  initialGoldRevealPlayed = false;
  // Use a conspicuous ingestion state instead of rendering zero-like strategy
  // cards while the first immutable snapshot is still unavailable.
  setRoot(renderGoldLoading());
  phaseGoldLoadingSkeleton();
  // Return the page controller before network I/O settles, so a route change
  // can abort the request and prevent a late response from replacing the next page.
  void loadData();
  // Return a controller so the SPA router (main.js normalizeController)
  // calls unmount() on navigation — previously the page returned undefined
  // and the abort controller / charts were never torn down.
  automaticRead = mountAutomaticRead(({signal}) => loadData({signal, automatic: true}), {
    signal: controller.signal, intervalMs: 300000,
    isBusy: () => goldReadPending || Boolean(document.activeElement?.closest("input,textarea")) || Boolean(document.querySelector('[data-gold-disclosure="policy"]')?.open),
  });
  return { unmount, pause: () => automaticRead?.pause(), resume: () => automaticRead?.resume() };
}

export function unmount() {
  automaticRead?.stop(); automaticRead = null; lastReadSignature = null; goldReadPending = false;
  controller?.abort?.();
  controller = null;
  loadVersion += 1;
  destroyChartsForPage("gold");
  latestData = null;
}

export const ready = true;
